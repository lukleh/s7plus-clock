#!/usr/bin/env python3
"""Set or synchronize the S7PLUS video clock via ONVIF."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
from http.client import HTTPException
from ipaddress import IPv4Address
import os
from pathlib import Path
import signal
import socket
import sys
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_ZONE = "Europe/Prague"
TOLERANCE_SECONDS = 10
REQUEST_DEADLINE_SECONDS = 10
MAX_RESPONSE_BYTES = 64 * 1024
NTP_REQUEST = Path(__file__).with_name("set-timezone.xml")
STATE_DIR = Path.home() / ".local" / "state" / "s7plus-clock"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"
ADDRESSING = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
DISCOVERY = "http://schemas.xmlsoap.org/ws/2005/04/discovery"
DEVICE_PORT = 8090
DEVICE_PATH = "/onvif/device_service"


def osd_target(instant, zone):
    if instant.utcoffset() is None:
        raise ValueError("An instant with a time zone is required")
    return instant.astimezone(zone)


def needs_correction(camera_clock, target):
    return abs((camera_clock - target.replace(tzinfo=None)).total_seconds()) > TOLERANCE_SECONDS


def fixed_rule(target):
    rules = {timedelta(0): "UTC0", timedelta(hours=1): "CET-1", timedelta(hours=2): "CEST-2"}
    rule = rules.get(target.utcoffset())
    if rule is None:
        raise ValueError("This firmware has only been verified with offsets UTC+0, UTC+1 and UTC+2")
    return rule


def parse_instant(value):
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if instant.utcoffset() is not None:
            return instant
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use an ISO 8601 timestamp with an explicit UTC offset")


def parse_xml(payload):
    # Parsing decoded text makes expat ignore any declared encoding, so a DTD
    # with expanding entities cannot be hidden from this check.
    text = payload.decode("utf-8-sig")
    if "<!DOCTYPE" in text:
        raise ValueError("XML with a DTD is not accepted")
    return ET.fromstring(text)


@contextmanager
def deadline(seconds):
    """Limit the whole block; a socket timeout only limits each single read."""

    def expire(signum, frame):
        raise TimeoutError("Camera did not finish its response in time")

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        # The default action would let an alarm that is already pending kill the process.
        signal.signal(signal.SIGALRM, signal.SIG_IGN)


def discovery_address(payload, sender, probe_id):
    try:
        root = parse_xml(payload)
        address = IPv4Address(sender)
    except (ET.ParseError, ValueError):
        return None
    if not address.is_private or root.findtext(f".//{{{ADDRESSING}}}RelatesTo") != probe_id:
        return None
    endpoint = f"http://{address}:{DEVICE_PORT}{DEVICE_PATH}"
    for match in root.findall(f".//{{{DISCOVERY}}}ProbeMatch"):
        if endpoint in match.findtext(f"{{{DISCOVERY}}}XAddrs", "").split():
            return address
    return None


def discover_addresses():
    probe_id = f"urn:uuid:{uuid4()}"
    probe = (
        f'<s:Envelope xmlns:s="{SOAP}" xmlns:a="{ADDRESSING}" xmlns:d="{DISCOVERY}" '
        'xmlns:n="http://www.onvif.org/ver10/network/wsdl"><s:Header>'
        f"<a:MessageID>{probe_id}</a:MessageID>"
        '<a:To s:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>'
        f'<a:Action s:mustUnderstand="1">{DISCOVERY}/Probe</a:Action></s:Header>'
        "<s:Body><d:Probe><d:Types>n:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>"
    )
    addresses = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        receiver.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        receiver.sendto(probe.encode(), ("239.255.255.250", 3702))
        deadline = monotonic() + 2
        while (remaining := deadline - monotonic()) > 0:
            receiver.settimeout(remaining)
            try:
                payload, (sender, _) = receiver.recvfrom(16384)
            except socket.timeout:
                break
            address = discovery_address(payload, sender, probe_id)
            if address is not None:
                addresses.add(address)
    return sorted(addresses)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Camera:
    def __init__(self, address):
        self.url = f"http://{IPv4Address(address)}:{DEVICE_PORT}{DEVICE_PATH}"
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, operation, body=""):
        xml = (
            f'<s:Envelope xmlns:s="{SOAP}" xmlns:tds="{DEVICE}" xmlns:tt="{SCHEMA}">'
            f"<s:Body><tds:{operation}>{body}</tds:{operation}></s:Body></s:Envelope>"
        )
        return self.send(xml.encode(), operation)

    def send(self, message, operation):
        request = Request(self.url, data=message, headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            with deadline(REQUEST_DEADLINE_SECONDS), self.opener.open(request, timeout=5) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            error.close()
            raise
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("Camera response is too large")
        root = parse_xml(payload)
        result = root.find(f"{{{SOAP}}}Body/{{{DEVICE}}}{operation}Response")
        if result is None:
            raise ValueError(f"Missing ONVIF response to {operation}")
        return result

    def serial_number(self):
        information = self.request("GetDeviceInformation")
        serial = information.findtext(f"{{{DEVICE}}}SerialNumber")
        if not serial or not serial.strip():
            raise ValueError("Camera did not report a serial number")
        return serial.strip()

    def verify_identity(self, expected_serial):
        if self.serial_number() != expected_serial:
            raise ValueError("Camera serial number does not match the configured device")

    def clock_state(self):
        response = self.request("GetSystemDateAndTime")
        # On this firmware this field is the wall clock rendered into RTSP.
        raw = response.find(f".//{{{SCHEMA}}}UTCDateTime")
        if raw is None:
            raise ValueError("Camera did not report its OSD clock")
        # A missing zone counts as a wrong one, so that a sync can restore it.
        rule = response.findtext(f".//{{{SCHEMA}}}TZ") or ""
        fields = ("Year", "Month", "Day", "Hour", "Minute", "Second")
        clock = datetime(*(int(raw.findtext(f".//{{{SCHEMA}}}{field}", "")) for field in fields))
        return clock, rule.strip()

    def set_osd_clock(self, wall_time, rule):
        # Despite the ONVIF field name, Manual writes the displayed wall clock.
        clock = wall_time.strftime("<tt:Hour>%H</tt:Hour><tt:Minute>%M</tt:Minute><tt:Second>%S</tt:Second>")
        date = wall_time.strftime("<tt:Year>%Y</tt:Year><tt:Month>%m</tt:Month><tt:Day>%d</tt:Day>")
        self.request(
            "SetSystemDateAndTime",
            "<tds:DateTimeType>Manual</tds:DateTimeType><tds:DaylightSavings>true</tds:DaylightSavings>"
            f"<tds:TimeZone><tt:TZ>{rule}</tt:TZ></tds:TimeZone>"
            f"<tds:UTCDateTime><tt:Time>{clock}</tt:Time><tt:Date>{date}</tt:Date></tds:UTCDateTime>",
        )


def find_camera(preferred, serial, discover):
    if preferred is not None:
        camera = Camera(preferred)
        try:
            camera.verify_identity(serial)
        except (OSError, HTTPException, ValueError, ET.ParseError):
            if not discover:
                raise
        else:
            return camera
    for address in discover_addresses():
        camera = Camera(address)
        try:
            camera.verify_identity(serial)
        except (OSError, HTTPException, ValueError, ET.ParseError):
            continue
        return camera
    raise ValueError("No camera with the configured serial replied on the local network")


def write_state(state, pending):
    state.seek(0)
    state.truncate()
    if pending:
        state.write("ntp-pending\n")
    state.flush()
    os.fsync(state.fileno())


def synchronize(camera, state, zone, when=None):
    state.seek(0)
    marker = state.read()
    if marker not in ("", "ntp-pending\n"):
        raise ValueError("Invalid local synchronization state")
    pending = bool(marker)
    observed, current_rule = camera.clock_state()
    target = osd_target(when if when is not None else datetime.now(timezone.utc), zone)
    rule = fixed_rule(target)
    mismatch = when is not None or needs_correction(observed, target) or current_rule != rule
    if not (mismatch or pending):
        return

    ntp_request = parse_xml(NTP_REQUEST.read_bytes())
    zone_element = ntp_request.find(f"{{{SOAP}}}Body/{{{DEVICE}}}SetSystemDateAndTime/{{{DEVICE}}}TimeZone/{{{SCHEMA}}}TZ")
    if zone_element is None:
        raise ValueError("NTP request template has no time zone")
    zone_element.text = rule
    started = monotonic()
    if mismatch:
        write_state(state, pending=True)
        camera.set_osd_clock(target, rule)
    camera.send(ET.tostring(ntp_request), "SetSystemDateAndTime")
    write_state(state, pending=False)

    sleep(2)
    corrected, stored_rule = camera.clock_state()
    if when is None:
        wrong_clock = needs_correction(corrected, osd_target(datetime.now(timezone.utc), zone))
    else:
        displayed_elapsed = (corrected - target.replace(tzinfo=None)).total_seconds()
        wrong_clock = abs(displayed_elapsed - (monotonic() - started)) > TOLERANCE_SECONDS
    if stored_rule != rule or wrong_clock:
        raise ValueError(f"Camera did not retain the corrected clock and zone: {corrected.isoformat()} {stored_rule}")
    print(f"{target.isoformat(timespec='seconds')}: OSD {observed.isoformat()} {current_rule} -> {corrected.isoformat()} {stored_rule}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", type=IPv4Address, nargs="?", help="Preferred camera IPv4 address")
    parser.add_argument("--serial", help="Expected ONVIF serial number")
    parser.add_argument("--discover", action="store_true", help="Find the configured camera when its address changes")
    parser.add_argument("--timezone", default=DEFAULT_ZONE, metavar="IANA_ZONE", help="Timezone (default: Europe/Prague)")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--identify", action="store_true", help="Print the camera serial without making a change")
    operation.add_argument("--check", action="store_true", help="Compare clocks without making a change")
    operation.add_argument("--preview", type=parse_instant, metavar="TIMESTAMP", help="Show the target time and offset without contacting the camera")
    operation.add_argument("--set-time", type=parse_instant, metavar="TIMESTAMP", help="Set the displayed clock to an explicit instant")
    args = parser.parse_args()
    if args.identify and args.serial is not None:
        parser.error("--identify cannot be used with --serial")
    try:
        zone = ZoneInfo(args.timezone)
        if args.preview:
            target = osd_target(args.preview, zone)
            print(f"{target.isoformat(timespec='seconds')} {fixed_rule(target)}")
            return 0
        if args.identify:
            if args.address is None:
                parser.error("--identify requires an explicit IPv4 address")
            print(Camera(args.address).serial_number())
            return 0
        if not args.serial or not args.serial.strip() or (args.address is None and not args.discover):
            parser.error("specify --serial and an IPv4 address or --discover")
        serial = args.serial.strip()
        if args.check:
            camera = find_camera(args.address, serial, args.discover)
            observed, current_rule = camera.clock_state()
            target = osd_target(datetime.now(timezone.utc), zone)
            rule = fixed_rule(target)
            print(f"Camera: {observed.isoformat()} {current_rule} | {zone.key}: {target.isoformat(timespec='seconds')} {rule}")
            return int(needs_correction(observed, target) or current_rule != rule)
        STATE_DIR.mkdir(parents=True, mode=0o700, exist_ok=True)
        state_path = STATE_DIR / sha256(serial.encode()).hexdigest()
        with state_path.open("a+", encoding="utf-8") as state:
            fcntl.flock(state, fcntl.LOCK_EX)
            camera = find_camera(args.address, serial, args.discover)
            synchronize(camera, state, zone, args.set_time)
    except (OSError, HTTPException, ValueError, ET.ParseError, ZoneInfoNotFoundError, OverflowError) as error:
        print(f"S7PLUS: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
