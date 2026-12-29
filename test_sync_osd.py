from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from ipaddress import IPv4Address
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from sync_osd import Camera, discovery_address, find_camera, fixed_rule, main, needs_correction, osd_target, parse_xml, synchronize

PRAGUE = ZoneInfo("Europe/Prague")


class ClockTests(unittest.TestCase):
    def test_prague_offsets_and_clock_changes(self):
        cases = (
            ("2027-01-15T12:00:00+00:00", "2027-01-15T13:00:00+01:00"),
            ("2027-03-28T00:59:59+00:00", "2027-03-28T01:59:59+01:00"),
            ("2027-03-28T01:00:00+00:00", "2027-03-28T03:00:00+02:00"),
            ("2027-07-15T12:00:00+00:00", "2027-07-15T14:00:00+02:00"),
            ("2027-10-31T00:59:59+00:00", "2027-10-31T02:59:59+02:00"),
            ("2027-10-31T01:00:00+00:00", "2027-10-31T02:00:00+01:00"),
        )
        for utc, expected in cases:
            with self.subTest(utc=utc):
                target = osd_target(datetime.fromisoformat(utc), PRAGUE)
                self.assertEqual(target.isoformat(), expected)
                self.assertEqual(fixed_rule(target), "CEST-2" if expected.endswith("+02:00") else "CET-1")

    def test_rejects_an_instant_without_timezone(self):
        with self.assertRaises(ValueError):
            osd_target(datetime(2027, 7, 15, 12), PRAGUE)

    def test_selects_london_and_rejects_an_unverified_offset(self):
        winter = datetime.fromisoformat("2027-01-15T12:00:00+00:00")
        summer = datetime.fromisoformat("2027-07-15T12:00:00+00:00")
        london = ZoneInfo("Europe/London")
        self.assertEqual(fixed_rule(osd_target(winter, london)), "UTC0")
        self.assertEqual(fixed_rule(osd_target(summer, london)), "CET-1")
        with self.assertRaisesRegex(ValueError, "only been verified"):
            fixed_rule(osd_target(winter, ZoneInfo("Asia/Kolkata")))

    def test_corrects_utc_and_old_season_but_accepts_small_drift(self):
        target = osd_target(datetime.fromisoformat("2027-07-15T12:00:00+00:00"), PRAGUE)
        self.assertTrue(needs_correction(datetime(2027, 7, 15, 12), target))
        self.assertTrue(needs_correction(datetime(2027, 7, 15, 13), target))
        for seconds, expected in ((-11, True), (-10, False), (10, False), (11, True)):
            with self.subTest(seconds=seconds):
                clock = datetime(2027, 7, 15, 14) + timedelta(seconds=seconds)
                self.assertEqual(needs_correction(clock, target), expected)

    def test_retries_ntp_after_the_clock_write_succeeds(self):
        camera = Mock()
        now = datetime.now(timezone.utc)
        target = osd_target(now, PRAGUE)
        corrected = (target.replace(tzinfo=None), fixed_rule(target))
        camera.clock_state.side_effect = [(corrected[0], "GMT0"), corrected, corrected]
        camera.send.side_effect = [TimeoutError("NTP request timed out"), None]
        with TemporaryFile(mode="w+") as state, patch("sync_osd.sleep"), patch("builtins.print"):
            with self.assertRaises(TimeoutError):
                synchronize(camera, state, PRAGUE)
            state.seek(0)
            self.assertEqual(state.read(), "ntp-pending\n")
            synchronize(camera, state, PRAGUE)
            state.seek(0)
            self.assertEqual(state.read(), "")
        camera.set_osd_clock.assert_called_once()
        self.assertEqual(camera.send.call_count, 2)

    def test_cli_requires_explicit_identity(self):
        with TemporaryDirectory() as state, patch("sync_osd.STATE_DIR", Path(state)), patch(
            "sync_osd.Camera"
        ) as camera, patch("sys.argv", ["sync_osd.py", "192.0.2.10"]), patch("sys.stderr"):
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)
        camera.assert_not_called()

    def test_identify_rejects_conflicting_options(self):
        for conflict in (["--check"], ["--serial", "EXAMPLE-001"]):
            arguments = ["sync_osd.py", "192.0.2.10", "--identify", *conflict]
            with self.subTest(conflict=conflict), patch("sys.argv", arguments), patch("sys.stderr"), patch("sync_osd.Camera") as camera:
                with self.assertRaises(SystemExit) as error:
                    main()
                self.assertEqual(error.exception.code, 2)
                camera.assert_not_called()

    def test_preview_never_contacts_camera(self):
        arguments = ["sync_osd.py", "--timezone", "Europe/London", "--preview", "2027-01-15T12:00:00Z"]
        with patch("sys.argv", arguments), patch("sync_osd.Camera") as camera, patch("builtins.print") as output:
            self.assertEqual(main(), 0)
        camera.assert_not_called()
        output.assert_called_once_with("2027-01-15T12:00:00+00:00 UTC0")

    def test_preview_rejects_an_overflowing_wall_clock(self):
        arguments = ["sync_osd.py", "--preview", "9999-12-31T23:59:59Z"]
        with patch("sys.argv", arguments), patch("sync_osd.Camera") as camera, patch("builtins.print"):
            self.assertEqual(main(), 2)
        camera.assert_not_called()

    def test_discovery_uses_the_probe_id_and_sender_endpoint(self):
        payload = b'''<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
          xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing"
          xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
          <s:Header><a:RelatesTo>urn:uuid:example</a:RelatesTo></s:Header>
          <s:Body><d:ProbeMatches><d:ProbeMatch>
            <d:XAddrs>http://192.0.2.10:8090/onvif/device_service</d:XAddrs>
          </d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>'''
        self.assertEqual(discovery_address(payload, "192.0.2.10", "urn:uuid:example"), IPv4Address("192.0.2.10"))
        self.assertIsNone(discovery_address(payload, "192.0.2.11", "urn:uuid:example"))
        self.assertIsNone(discovery_address(payload, "192.0.2.10", "urn:uuid:other"))

    def test_xml_is_read_as_utf8_and_never_with_a_dtd(self):
        dtd = '<!DOCTYPE a [<!ENTITY x "xxxx">]><a>&x;</a>'
        for payload in (dtd.encode(), dtd.encode("utf-16"), b'<?xml version="1.0" encoding="cp037"?>' + dtd.encode("cp037")):
            with self.subTest(payload=payload[:20]), self.assertRaises((ValueError, ET.ParseError)):
                parse_xml(payload)
        # An unknown declared encoding must not crash; the content is UTF-8 anyway.
        self.assertEqual(parse_xml(b'<?xml version="1.0" encoding="UNRECOGNIZED"?><a/>').tag, "a")

    def test_address_change_falls_back_to_matching_serial(self):
        wrong, rediscovered = Mock(), Mock()
        wrong.verify_identity.side_effect = ValueError("Wrong device")
        with patch("sync_osd.Camera", side_effect=[wrong, rediscovered]), patch(
            "sync_osd.discover_addresses", return_value=[IPv4Address("192.0.2.11")]
        ):
            self.assertIs(find_camera(IPv4Address("192.0.2.10"), "EXAMPLE-001", True), rediscovered)
        wrong.verify_identity.assert_called_once_with("EXAMPLE-001")
        wrong.clock_state.assert_not_called()
        rediscovered.verify_identity.assert_called_once_with("EXAMPLE-001")

    def test_explicit_clock_uses_requested_instant(self):
        camera = Mock()
        instant = datetime.fromisoformat("2027-07-15T12:00:00+00:00")
        target = osd_target(instant, PRAGUE)
        camera.clock_state.side_effect = [(datetime(2027, 7, 15, 12), "UTC0"), (target.replace(tzinfo=None), "CEST-2")]
        with TemporaryFile(mode="w+") as state, patch("sync_osd.sleep"), patch("builtins.print"):
            synchronize(camera, state, PRAGUE, when=instant)
        camera.set_osd_clock.assert_called_once_with(target, "CEST-2")

    def test_invalid_recovery_state_does_not_trigger_a_write(self):
        camera = Mock()
        with TemporaryFile(mode="w+") as state:
            state.write("invalid marker\n")
            with self.assertRaisesRegex(ValueError, "Invalid local synchronization state"):
                synchronize(camera, state, PRAGUE)
        self.assertEqual(camera.mock_calls, [])

    def test_wrong_device_does_not_read_or_write_clock(self):
        arguments = ["sync_osd.py", "192.0.2.10", "--serial", "EXAMPLE-001", "--check"]
        with patch("sys.argv", arguments), patch("sync_osd.Camera") as camera, patch("builtins.print"):
            camera.return_value.verify_identity.side_effect = ValueError("Wrong device")
            self.assertEqual(main(), 2)
            camera.return_value.verify_identity.assert_called_once_with("EXAMPLE-001")
            camera.return_value.clock_state.assert_not_called()
            camera.return_value.set_osd_clock.assert_not_called()

    def test_device_redirect_is_rejected(self):
        paths = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/different-endpoint")
                self.end_headers()

            def do_GET(self):
                paths.append(self.path)
                self.send_error(404)

            def log_message(self, format, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), RedirectHandler) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                camera = Camera("127.0.0.1")
                camera.url = f"http://127.0.0.1:{server.server_port}/onvif/device_service"
                with self.assertRaises(HTTPError) as error:
                    camera.serial_number()
                self.assertEqual(error.exception.code, 302)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(paths, ["/onvif/device_service"])



SOAP = "http://www.w3.org/2003/05/soap-envelope"
TDS = "{http://www.onvif.org/ver10/device/wsdl}"
TT = "{http://www.onvif.org/ver10/schema}"
SERIAL = "EXAMPLE-001"


class FakeClock(HTTPServer):
    """Loopback device with the response shape and clock quirks of firmware 1.2.1."""

    def __init__(self, clock, rule):
        super().__init__(("127.0.0.1", 0), FakeClockHandler)
        self.set_clock(clock)
        self.rule = rule
        self.writes = []
        self.keeps_rule = True
        self.ntp_overwrites_with = None
        self.raw_response = None

    def set_clock(self, clock):
        self.base, self.started = clock, monotonic()

    def clock(self):
        return self.base + timedelta(seconds=monotonic() - self.started)

    def handle_error(self, request, client_address):
        pass  # A client that gives up early is expected in the deadline test.

    def handle_operation(self, operation):
        name = operation.tag.replace(TDS, "")
        if name == "GetDeviceInformation":
            return name, (
                "<tds:Manufacturer>HK</tds:Manufacturer><tds:Model>G83.0</tds:Model>"
                f"<tds:FirmwareVersion>1.2.1</tds:FirmwareVersion><tds:SerialNumber>{SERIAL}</tds:SerialNumber>"
                "<tds:HardwareId>1.0</tds:HardwareId>"
            )
        if name == "GetSystemDateAndTime":
            wall = self.clock()
            zone = "" if self.rule is None else f"<tt:TimeZone>\n<tt:TZ>{self.rule}</tt:TZ>\n</tt:TimeZone>"
            # LocalDateTime adds the offset a second time, as the real device does.
            return name, (
                "<tds:SystemDateAndTime><tt:DateTimeType>Manual</tt:DateTimeType>"
                f"<tt:DaylightSavings>false</tt:DaylightSavings>{zone}"
                f"<tt:UTCDateTime>{self.fields(wall)}</tt:UTCDateTime>"
                f"<tt:LocalDateTime>{self.fields(wall + timedelta(hours=1))}</tt:LocalDateTime></tds:SystemDateAndTime>"
            )
        if name != "SetSystemDateAndTime":
            raise AssertionError(f"Unexpected operation {name}")
        if operation.findtext(f"{TDS}DaylightSavings") != "true":
            raise AssertionError("Writes were only verified with DaylightSavings=true")
        kind = operation.findtext(f"{TDS}DateTimeType")
        rule = operation.findtext(f"{TDS}TimeZone/{TT}TZ")
        written = None
        if kind == "Manual":
            names = ("Year", "Month", "Day", "Hour", "Minute", "Second")
            written = datetime(*(int(operation.findtext(f"{TDS}UTCDateTime//{TT}{field}")) for field in names))
            self.set_clock(written)
            if self.keeps_rule:
                self.rule = rule
        elif self.ntp_overwrites_with is not None:
            self.set_clock(self.ntp_overwrites_with)
        self.writes.append((kind, rule, written))
        return name, ""

    @staticmethod
    def fields(value):
        return value.strftime(
            "<tt:Time><tt:Hour>%H</tt:Hour><tt:Minute>%M</tt:Minute><tt:Second>%S</tt:Second></tt:Time>"
            "<tt:Date><tt:Year>%Y</tt:Year><tt:Month>%m</tt:Month><tt:Day>%d</tt:Day></tt:Date>"
        )


class FakeClockHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = ET.fromstring(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.raw_response is not None:
            self.server.raw_response(self)
            return
        name, content = self.server.handle_operation(body.find(f"{{{SOAP}}}Body")[0])
        payload = (
            f'<?xml version="1.0"?>\n<soap:Envelope xmlns:soap="{SOAP}" xmlns:tds="{TDS[1:-1]}" xmlns:tt="{TT[1:-1]}">\n'
            f"<soap:Body>\n<tds:{name}Response>{content}</tds:{name}Response>\n</soap:Body>\n</soap:Envelope>"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass


class DeviceTests(unittest.TestCase):
    """Drive the command line against a fake device on loopback."""

    def device(self, clock=None, rule="CET-1"):
        device = FakeClock(clock or datetime(2027, 1, 15, 13), rule)
        thread = Thread(target=device.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(device.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(device.shutdown)
        return device

    def run_cli(self, device, *arguments, now="2027-01-15T12:00:00+00:00", serial=SERIAL):
        started, first = monotonic(), datetime.fromisoformat(now)

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return (first + timedelta(seconds=monotonic() - started)).astimezone(tz)

        command = ["sync_osd.py", "127.0.0.1", "--serial", serial, *arguments]
        output, errors = StringIO(), StringIO()
        with TemporaryDirectory() as state, patch("sync_osd.STATE_DIR", Path(state)), patch(
            "sync_osd.DEVICE_PORT", device.server_port
        ), patch("sync_osd.datetime", Now), patch("sync_osd.sleep"), patch(
            "sync_osd.discover_addresses", side_effect=AssertionError("The tests must stay off the network")
        ), patch("sys.argv", command), patch("sys.stdout", output), patch("sys.stderr", errors):
            code = main()
        return code, output.getvalue() + errors.getvalue()

    def test_writes_the_local_wall_clock_and_then_asks_for_ntp(self):
        cases = (
            ("2027-07-15T12:00:00+00:00", [], "CEST-2", datetime(2027, 7, 15, 14)),
            ("2027-01-15T12:00:00+00:00", [], "CET-1", datetime(2027, 1, 15, 13)),
            ("2027-07-15T12:00:00+00:00", ["--timezone", "Europe/London"], "CET-1", datetime(2027, 7, 15, 13)),
        )
        for now, arguments, rule, expected in cases:
            with self.subTest(now=now, arguments=arguments):
                device = self.device(datetime(2027, 3, 2, 1), "GMT0")
                code, output = self.run_cli(device, *arguments, now=now)
                self.assertEqual(code, 0, output)
                (kind, written_rule, clock), ntp = device.writes
                self.assertEqual((kind, written_rule), ("Manual", rule))
                self.assertLess(abs(clock - expected), timedelta(seconds=3))
                self.assertEqual(ntp, ("NTP", rule, None))

    def test_set_time_writes_the_requested_instant(self):
        device = self.device()
        code, output = self.run_cli(device, "--set-time", "2027-07-15T14:05:06+02:00")
        self.assertEqual(code, 0, output)
        self.assertEqual(device.writes, [("Manual", "CEST-2", datetime(2027, 7, 15, 14, 5, 6)), ("NTP", "CEST-2", None)])

    def test_leaves_a_correct_clock_alone(self):
        device = self.device(datetime(2027, 1, 15, 13, 0, 3))
        code, output = self.run_cli(device)
        self.assertEqual((code, output, device.writes), (0, "", []))

    def test_corrects_drift_in_both_directions_with_the_right_zone(self):
        for seconds in (-60, 60):
            with self.subTest(seconds=seconds):
                device = self.device(datetime(2027, 1, 15, 13) + timedelta(seconds=seconds))
                self.assertEqual(self.run_cli(device)[0], 0)
                self.assertEqual([write[0] for write in device.writes], ["Manual", "NTP"])
                self.assertLess(abs(device.writes[0][2] - datetime(2027, 1, 15, 13)), timedelta(seconds=3))

    def test_restores_a_missing_zone(self):
        device = self.device(rule=None)
        self.assertEqual(self.run_cli(device, "--check")[0], 1)
        self.assertEqual(self.run_cli(device)[0], 0)
        self.assertEqual(device.rule, "CET-1")

    def test_reports_a_device_that_does_not_keep_the_change(self):
        for arguments in ([], ["--set-time", "2027-01-15T12:00:00Z"]):
            for failure in ({"keeps_rule": False}, {"ntp_overwrites_with": datetime(2027, 1, 15, 12)}):
                with self.subTest(arguments=arguments, failure=failure):
                    device = self.device(datetime(2027, 1, 15, 12), "GMT0")
                    vars(device).update(failure)
                    code, output = self.run_cli(device, *arguments)
                    self.assertEqual(code, 2)
                    self.assertIn("did not retain", output)

    def test_check_exit_codes_and_no_writes(self):
        right, wrong = datetime(2027, 1, 15, 13), datetime(2027, 1, 15, 12)
        for clock, rule, expected in ((right, "CET-1", 0), (wrong, "CET-1", 1), (right, "GMT0", 1)):
            with self.subTest(clock=clock, rule=rule):
                device = self.device(clock, rule)
                self.assertEqual(self.run_cli(device, "--check")[0], expected)
                self.assertEqual(device.writes, [])

    def test_never_writes_to_a_device_with_another_serial(self):
        device = self.device(datetime(2027, 1, 15, 12), "GMT0")
        code, output = self.run_cli(device, serial="EXAMPLE-002")
        self.assertEqual((code, device.writes), (2, []))
        self.assertIn("serial number", output)

    def test_reports_a_response_without_the_requested_operation(self):
        device = self.device()

        def fault(handler):
            payload = f'<s:Envelope xmlns:s="{SOAP}"><s:Body><s:Fault/></s:Body></s:Envelope>'.encode()
            handler.send_response(200)
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)

        device.raw_response = fault
        code, output = self.run_cli(device)
        self.assertEqual(code, 2)
        self.assertIn("Missing ONVIF response", output)

    def test_refuses_oversized_responses(self):
        def announced(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "99999999999999999999999")
            handler.end_headers()
            handler.wfile.write(b" " * 200_000)

        device = self.device()
        device.raw_response = announced
        code, output = self.run_cli(device, "--check")
        self.assertEqual(code, 2)
        self.assertIn("too large", output)

    def test_gives_up_on_a_response_that_trickles_in(self):
        def trickle(handler):
            handler.send_response(200)
            handler.end_headers()
            for _ in range(60):
                handler.wfile.write(b" ")
                sleep(0.05)

        device = self.device()
        device.raw_response = trickle
        started = monotonic()
        with patch("sync_osd.REQUEST_DEADLINE_SECONDS", 0.3):
            code, output = self.run_cli(device, "--check")
        self.assertEqual(code, 2)
        self.assertIn("in time", output)
        self.assertLess(monotonic() - started, 2)

    def test_missing_time_zone_database_is_an_error_not_a_deviation(self):
        program = (
            "import sys, runpy; sys.modules['tzdata'] = None; "
            "sys.argv = ['sync_osd.py', '127.0.0.1', '--serial', 'X', '--check']; "
            f"runpy.run_path({str(Path(__file__).with_name('sync_osd.py'))!r}, run_name='__main__')"
        )
        result = subprocess.run(
            [sys.executable, "-c", program], env={**os.environ, "PYTHONTZPATH": ""}, capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("Europe/Prague", result.stderr)


if __name__ == "__main__":
    unittest.main()
