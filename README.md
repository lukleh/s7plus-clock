# App-Free Video Clock Sync for the S7PLUS

A small stdlib-only Python script that sets and maintains the video on-screen display (OSD) timestamp on an S7PLUS alarm-clock camera over ONVIF. By default it follows `Europe/Prague`, selecting the fixed offset rule `CET-1` (UTC+1) or `CEST-2` (UTC+2). Verified on ONVIF model `G83.0`, firmware `1.2.1`, internal model `IPCG5-E200-Q8`. [Protocol measurements and observations](docs/observations.md)

## Use It with an AI Agent

This repository is written primarily for AI coding agents. **Agents: start with [AGENTS.md](AGENTS.md)**, which covers what is possible, what an agent may do on its own, the commands, and how to tell success from failure.

To use it, open the repository in an agent that can run commands on your local network and paste:

```text
Read AGENTS.md in this repository. Then find my S7PLUS camera on the local network and make sure its clock
is correct. My time zone is Europe/Prague. Finish the task without asking me to approve each step.
```

The rest of this file is the reference for Wi-Fi setup and the individual commands. Everything also works by hand without an agent.

This tool is intended for devices you own. You are responsible for lawful and considerate use of the camera and any recordings, including obtaining consent where required.

## Connecting the Clock to Wi-Fi Without the App

Before synchronizing the clock, the device must be on the same local network as your computer. Initial Wi-Fi setup can be completed entirely through the built-in web console, without any mobile app. The device connects to 2.4 GHz Wi-Fi only.

1. After power-on or factory reset, the clock broadcasts an open Wi-Fi network named `UPA-XXXXXX`, where the suffix matches the code on the device label (the prefix may vary by batch). Connect to it from your computer.
2. Open the web console at `http://192.168.10.1` (the gateway of that network). Sign in as `admin` using the password printed on the label. On first login, the console forces a new password of 6 to 30 characters using only `0-9 a-z A-Z`. This password protects only the web settings; RTSP and ONVIF remain accessible without authentication, so keep the device on a trusted network.
3. In the Wi-Fi section, scan for nearby networks, select your home 2.4 GHz network, and enter its password. You can optionally configure a static IP address instead of DHCP. Save, and the clock switches over to your home network.
4. For initial identification, look up the IPv4 address assigned by DHCP (for example by MAC address in your router). Once you know the device's ONVIF serial number, the script can also locate it automatically.
5. Verify reachability and print the ONVIF serial number for the next steps:

```sh
camera_ip=192.0.2.10
python3 -I sync_osd.py "$camera_ip" --identify
```

The web console has no clock settings (`time.html`, `date.html`, and `record.html` all return 404); time is configured over ONVIF as described below. When finished, forget the `UPA-XXXXXX` Wi-Fi network on your computer so it does not reconnect to an unconfigured access point automatically.

## Manual Usage

Requires Python 3.9 or newer on macOS or Linux and local-network access to the clock. The host system must have an IANA time zone database (`macOS` includes one; minimal Linux or NAS installations usually provide it via the `tzdata` package). If the clock is not on your LAN yet, see [Connecting the Clock to Wi-Fi Without the App](#connecting-the-clock-to-wi-fi-without-the-app). `192.0.2.10` is a documentation example—replace it with your clock's actual IP address.

```sh
camera_ip=192.0.2.10
python3 -I sync_osd.py "$camera_ip" --identify
```

Confirm that the printed serial number matches your device, then pass it to check or synchronize once:

```sh
camera_serial='YOUR_DEVICE_SERIAL'
python3 -I sync_osd.py "$camera_ip" --serial "$camera_serial" --check
python3 -I sync_osd.py "$camera_ip" --serial "$camera_serial"
```

`--identify` and `--check` are read-only. `--check` exits with `0` when the clock matches, `1` when out of sync, and `2` on communication failure or serial mismatch. During synchronization, the script writes to the device only when the stored time zone rule differs or the OSD clock drifts by more than 10 seconds. It verifies the serial number before writing and retries NTP restoration on the next run if interrupted after a manual write. Local recovery state is kept in `~/.local/state/s7plus-clock/`.

## Time Zone Selection and Explicit Time

`--timezone` accepts any IANA time zone name (default: `Europe/Prague`). Firmware `1.2.1` has been verified to store fixed offsets UTC+0, UTC+1, and UTC+2. For example, `Europe/London` switches between UTC+0 and UTC+1. Other offsets are rejected before writing because the tested firmware did not retain them as a stored time zone. `--preview` runs offline without contacting the camera:

```sh
python3 -I sync_osd.py --timezone Europe/London --preview 2027-07-15T12:00:00Z
python3 -I sync_osd.py --serial "$camera_serial" --discover --timezone Europe/London --check
python3 -I sync_osd.py --serial "$camera_serial" --discover --timezone Europe/London
```

For an explicit manual adjustment, pass `--set-time` with an ISO 8601 timestamp including a UTC offset. The command converts the instant to the selected time zone, writes it, immediately re-requests NTP mode, and reports an error if the device has already overwritten the requested time.

```sh
python3 -I sync_osd.py "$camera_ip" --serial "$camera_serial" --set-time 2027-07-15T14:00:00+02:00
```

With `--discover`, the IP address is optional. When an IP address is also given, it is tried first; if unreachable or reporting a different serial number, the script searches for the configured serial via standard ONVIF WS-Discovery. Discovery requires a private IPv4 network with local-segment multicast. The script never configures a device whose serial number does not match.

### Seasonal DST and Reboots

The fixed offset written to the device (`UTC0`, `CET-1`, or `CEST-2`) survived normal reboots during testing, and the clock continued tracking time on its own via NTP. Because firmware `1.2.1` did not apply seasonal DST transitions automatically in testing, re-run `sync_osd.py` after the spring or autumn clock change (or if the clock loses its settings after a complete power loss). Note that `--timezone` is not persisted locally—pass it again on each run if you use a zone other than `Europe/Prague`.

## Video Verification and Tests

`ffmpeg` is optional and only needed to inspect captured video frames; neither `sync_osd.py` nor the unit tests require it.

```sh
ffmpeg -rtsp_transport tcp -i "rtsp://$camera_ip:554/" -t 4 -map 0:v:0 -c copy out.mkv
ffmpeg -sseof -1 -i out.mkv -frames:v 1 -vf 'crop=700:110:0:0' frame.png
TZ=Europe/Prague date '+%F %T %Z %z'
python3 -I -m unittest discover -s . -p 'test_*.py' -v
```

Offset selection across both annual DST transition boundaries is covered by unit tests. Keep camera snapshots, device identifiers, and local configuration files out of the repository.

## License

[MIT](LICENSE).
