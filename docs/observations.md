# S7PLUS Verification Observations

## Firmware and Interface Identification

The tested alarm-clock camera runs firmware `1.2.1`. ONVIF reported manufacturer `HK`, model `G83.0`, and hardware ID `1.0`. HiKam discovery reported internal model `IPCG5-E200-Q8`. Identifiers specific to the individual unit are omitted.

| Interface | Observation |
| --- | --- |
| TCP 80 | `luozewen-Webs` web console for Wi-Fi/network setup, admin password, system info, logs, firmware upload, and reboot. No clock setting was present in the examined console. |
| TCP 554 | RTSP. Paths `/`, `/11`, `/12`, `/onvif1`, and `/onvif2` worked without authentication. Observed main stream: 2304 × 1296, H.264 or H.265 video, plus G.711 audio. |
| TCP 8090 | ONVIF, including `/onvif/device_service`, without authentication. |
| TCP 6008 and 8092 | Open during port scans. Purpose not confirmed. |
| UDP 3702 and 8899 | ONVIF WS-Discovery and HiKam "Shake" discovery. |
| UDP 32108 | PPPP discovery. Replies arrived from a varying ephemeral source port. Authenticated time writes over PPPP were not verified. |

A full scan covered ports 1–65535 for both TCP and UDP. Most UDP ports reported `open|filtered` due to ICMP rate limiting; confirmed services above are based on targeted probes and application-level responses.

## What ONVIF Exposes

Service inventory started with read-only operations. The firmware advertises Device, Media, Imaging, Events, PTZ, and Analytics services. Successful configuration reads do not by themselves guarantee that corresponding write operations take effect.

| Area | Firmware response |
| --- | --- |
| Audio | `GetAudioSources` returned one audio input. Both fixed profiles share the same G.711 audio configuration. `GetAudioSourceConfigurationOptions` lists the input token option. `GetAudioOutputs` is unsupported and no separate DeviceIO service was advertised. Controlling the physical microphone via ONVIF could not be confirmed. |
| Video | Two fixed profiles, `mainStream` (2304 × 1296) and `subStream` (640 × 360), backed by a single video source. `GetSnapshotUri` returns a snapshot URI. Imaging reads brightness, contrast, saturation, and sharpness. No option to disable the camera sensor or video feed entirely was found. `GetOSDs` is unsupported. |
| Motion and battery | `GetEventProperties` advertised `RuleEngine/CellMotionDetector/Motion`. No battery level, charging state, or power events appeared, and no dedicated battery query was advertised. |
| PTZ | `GetNodes` advertised PTZ ranges, but neither media profile included a `PTZConfiguration`. Physical movement does not apply to this fixed-lens clock and was not tested. |

[ONVIF Standard Operation Index](https://www.onvif.org/onvif/ver20/util/operationIndex.html)

The firmware allowed creating a temporary media profile containing only a video source and video encoder. `GetProfiles` confirmed that the temporary profile had no audio configuration, but connecting to its `GetStreamUri` timed out after 15 seconds. After deleting the test profile, both original profiles matched their pre-test state. Recording video without audio works reliably on the client side using `-map 0:v:0 -an` (`ffprobe` confirmed a single HEVC track and no audio track in the saved file), while the default RTSP stream continues serving audio.

The web console on port 80 exposes login and password endpoints (`formHiKamLogin`, `formHiKamFirstModifyPwd`, `formHiKamModifyPwd`), network configuration (`formHiKamSearchWifi`, `formHiKamConfigWifi`, `formHiKamConfigStatic`), system info, log download, file upload, and reboot (`formHiKamReboot`). In setup mode the clock broadcasts an open Wi-Fi access point with the console at `192.168.10.1`. Login uses `admin` and the password on the label; first login forces a new 6–30 character alphanumeric password (`0-9 a-z A-Z`). No time or date page exists in the console (`time.html`, `date.html`, and `record.html` return 404), so clock configuration is handled via ONVIF. Wi-Fi onboarding steps are in the [README](../README.md).

## Video OSD Clock Behavior

- `GetSystemDateAndTime` on this firmware continued reporting `Manual` even after an `NTP` request. Its `UTCDateTime` field matched the wall-clock timestamp rendered into the RTSP video stream (even when set to local time), while `LocalDateTime` applied the offset a second time.
- `SetSystemDateAndTime` with `Manual`, `DaylightSavings=true`, the desired POSIX time zone string, and a timestamp in `UTCDateTime` directly set the clock rendered into the video OSD. For that reason, the sync script writes the target local wall-clock time in `Manual` mode and follows up with an `NTP` request carrying the same fixed time zone rule. The script does not modify the device's NTP server configuration. [ONVIF Device Management WSDL](https://github.com/onvif/specs/blob/development/wsdl/ver10/device/wsdl/devicemgmt.wsdl)
- Sending an `NTP` request alone when changing the time zone sometimes returned HTTP 200 while retaining the previous rule. A `Manual` write with current UTC followed by an `NTP` request carrying the full Prague POSIX rule `CET-1CEST,M3.5.0/2,M10.5.0/3` initially restored winter OSD time, but that result did not reproduce consistently across reboots.
- When simulating a spring DST jump via `Manual`, the OSD simply rendered the literal timestamp supplied in `UTCDateTime`. A temporary local NTP server was accepted via `SetNTP`, yet the device did not query it within the observation window and reverted NTP configuration to DHCP after reboot. A third test kept normal UTC time and staged a synthetic POSIX DST transition boundary later the same day: the device reported the rule as stored, yet 155 seconds after crossing the boundary the OSD remained on UTC+1.
- Writing a fixed offset rule `CEST-2` switched the OSD to UTC+2 and survived a normal reboot. Running `sync_osd.py` on the Mac detected the seasonal mismatch in winter and corrected the rule back to `CET-1` and the OSD back to UTC+1, after which the clock maintained accurate time over NTP on its own. This fixed-offset approach is what `sync_osd.py` implements.

A real calendar DST transition under continuous operation and behavior after a complete power loss (including battery depletion) have not yet been observed on the live device. `Europe/Prague` offset calculation across both annual DST boundaries is covered by unit tests.

In live testing, the tool also wrote `UTC0`, read back the expected clock, and restored `CET-1`. Writes attempted with offsets −5:00, +5:30, and +5:45 partially shifted the displayed hour, but the firmware did not return a stored time zone rule afterward, so the tool rejects unverified offsets up front. Live WS-Discovery testing located the right unit by serial number even when given an intentionally unreachable preferred IP address (without changing the router's actual DHCP lease).

## Mobile Apps and Alternative Paths

Static analysis of HiKam 3.0.22 (`com.hikam`), HiKam Pro 5.8.4, and ULar 1.25.3 (`com.ular.android`) showed that ULar handles `IPCG5-E200-Q8` via the native JNI function `P2PClientSdkSetDeviceTimeZone`. It passes an integer index derived from the whole-hour offset (`12` for UTC+1, `13` for UTC+2)—a one-shot fixed offset rather than a seasonal DST rule. No standalone authenticated client SDK usable from Python on macOS was found. During static analysis on the Mac, none of the mobile packages or native libraries were executed. [HiKam App Distribution](https://support.hikam.de/support/solutions/articles/16000007488-mobile-app-f%C3%BCr-android-und-ios-hikam-und-hikam-pro) · [ULar on Google Play](https://play.google.com/store/apps/details?id=com.ular.android)

### Physical Display, Alarm, Microphone, and Battery

ULar supports multiple camera families; `IPCG5-E200-Q8` appears in its HiKam model list. Some UI controls appear only after a connected device reports capability flags or a specific subtype. The table below summarizes what decompiled ULar 1.25.3 shows versus what has been verified without the app.

| Feature | What ULar does | Verified on the device without the app |
| --- | --- | --- |
| Physical LED display and video OSD | `VideoControlFrag` queries 12/24-hour format (`is24hour`) via `P2PClientSdkGetTimeDisplay`, while video timestamp visibility uses `P2PClientSdkGetOsdSwitch`. Onboarding (`GuideConnectActivity`) writes 12/24-hour display format via `P2PClientSdkSetTimeDisplay` on subtypes with a front clock display. | ONVIF controls the video OSD timestamp (24-hour). Physical LED display sync and switching the front LED display from 12-hour to 24-hour mode have not been achieved without the app. |
| Alarm clock | No alarm-time or snooze configuration was found in the inspected app code; `AlarmControlFrag` manages motion/security alert schedules. | Local or remote alarm-clock control has not been verified; the generic FCC installation manual does not document it. |
| Microphone | `VideoControlFrag` queries `P2PClientSdkGetLiveMuteSwitch` and `P2PClientSdkGetRecordMuteSwitch` and provides matching write calls for live and recorded mute, gated on device capability responses, plus local player mute. | Both fixed ONVIF profiles include the G.711 audio source and default RTSP streams carry audio. Whether ULar's mute switches affect RTSP or disable the hardware microphone on this unit remains unverified. |
| Battery status | `DeviceControlFrag` and `MonitorActivity` call `GetBatteryInfo` on supported subtypes, parsing `power_value`, `supply_mode`, and `battery_status`. | This unit's subtype and response to `GetBatteryInfo` could not be confirmed without an authenticated P2P session. ONVIF advertises no battery state or battery events. |

[S7PLUS Installation Manual (FCC Filing)](https://device.report/manual/16913427)

### Live RTSP Audio and Web Console Battery Check

On firmware `1.2.1`, RTSP paths `/`, `/onvif1`, and `/onvif2` streamed G.711 A-law audio. Across roughly four-second test captures (measured without saving audio to disk), each stream delivered 32,160 decoded audio samples with peaks around −29 to −24 dBFS. This represents the baseline state before toggling any ULar mute switches. Toggling those switches requires an authenticated P2P session with the device, which could not be established from a standalone local client, so their effect on RTSP remains unverified.

If testing against the mobile app later, toggle one switch at a time, open a fresh RTSP connection for each measurement against a consistent sound source, verify audio track presence with `ffprobe` and levels with `volumedetect`, and restore both switches afterward:

```sh
ffmpeg -nostdin -hide_banner -rtsp_transport tcp -i "rtsp://$camera_ip:554/onvif1" \
  -map 0:a:0 -vn -t 4 -af volumedetect -f null -
```

Read-only ONVIF queries (`GetServices`, `GetScopes`, `GetEventProperties`) returned no battery, charging, or power-source data; motion detection was the only advertised event topic. In the web console, `system.html` displays device ID and firmware version, while `formHiKamSystemInfo` returns code `1` (redirecting to login) when unauthenticated and exposes no battery percentage or power mode.

### Direct PPPP from Python and Android Emulator Attempts

Over UDP port 32108, Python received the expected 24-byte PPPP discovery reply directly from the clock, confirming LAN presence of the P2P service. Discovery replies do not authenticate the device password and expose no display-format, mute, or battery fields. In ULar 1.25.3, those operations (`P2PClientSdkGetTimeDisplay`, `P2PClientSdkSetTimeDisplay`, mute reads/writes, and battery queries) are declared as Android JNI calls taking the device ID and password. Inspecting the ARM64 `libp2pndk.so` binary confirmed that it is an Android ELF linking against Android system libraries including `liblog.so` and `libjnigraphics.so`, so Python on macOS cannot load it directly even on Apple Silicon (ARM64). No standalone client SDK or documented Python API for authenticating to this model was found in vendor documentation; HiKam documents mobile apps, ONVIF, and Windows HiKamPC for specific camera models without confirming S7PLUS support. [HiKam Supported Platforms](https://support.hikam.de/support/solutions/articles/16000010273-what-platforms-i-can-choose-for-running-hikam-software-) · [Models Supported by HiKamPC](https://support.hikam.de/support/solutions/articles/16000091044-hikam-pc-software-f%C3%BCr-kameras-der-2-generation-s6l-s6-q8-a7-2-gen-)

In an isolated ARM64 Android emulator, a small Java probe run via ADB received the same 24-byte PPPP discovery reply from the clock over UDP 32108. With emulator networking disabled before library loading, Android loaded all ten bundled native `.so` dependencies, but `libp2pndk.so` aborted inside `JNI_OnLoad` due to the missing ULar class `com.jwkj.media.DecoderHelper`, and adding a minimal stub triggered a subsequent JNI class-lookup failure (`java_class == null`). The native library expects broader Java classes from the app, and static inspection showed that normal client initialization in ULar also relies on an app account context and app configuration directory. [Android NDK JNI Tips](https://developer.android.com/ndk/guides/jni-tips)

In a follow-up test, the isolated ARM64 Android emulator installed the full ULar 1.25.3 (`com.ular.android`) split-APK bundle previously downloaded from APKPure, but launching it (both offline and online) immediately triggered Google Play license verification (`com.pairip.licensecheck`) and redirected to the Google Play sign-in screen before reaching camera setup (the test bundle was removed afterward). Checking the S7Plus product page, ULarDirect support center, and the manufacturer manual turned up no official standalone APK download outside Google Play; the manual references both ULar and ULarCam, which are listed as separate apps on Google Play. No authenticated PPPP session was established, leaving 12/24-hour physical LED display switching, RTSP mute switch behavior, and battery queries unverified. [S7Plus Product Page](https://ulardirect.com/product/4k-clock-camera-for-remote-monitoring-hidden-camera-for-elderly-with-wifi-6-no/) · [ULarDirect Support](https://ulardirect.com/faq/) · [ULarCam on Google Play](https://play.google.com/store/apps/details?id=com.unioncam.android)

### Firmware image availability

No firmware image for the tested S7PLUS firmware `1.2.1` was found in the local files, the public manufacturer documentation, or the FCC exhibits. HiKam publishes release notes for the Q8 2nd generation. Compatibility of that firmware with the S7PLUS is unverified. [S7PLUS FCC exhibits](https://fccid.io/2BON2-S7PLUS) · [HiKam Q8 release notes](https://support.hikam.de/support/solutions/articles/16000096521-firmware-1-1-18-f%C3%BCr-hikam-q8-2-gen-release-notes)

The S7PLUS web console exposes a file upload and a log download. The inspected pages provided no firmware export.

Static inspection of the ARM64 build of ULar 1.25.3 traced the HiKam version check to `P2P_Client_SDK_QueryDeviceVersion_Adv` in `libp2pndk.so`. The separate upgrade routine calls `P2P_Client_SDK_QueryUpgradeAddr` before sending a device message.

The exported function checks for a registered SDK client handle. The underlying `ProtoHCSPlatform::QueryUpgradeAddr` checks internal state and copies a stored address and port to the caller. It makes no network request. A separate response handler, `process_get_upms_addr_resp`, can update the stored port. The lookup returns no firmware filename, URL or image data.

Calling this function alone from Python cannot discover the server from a model number. No initialized client session was available to read a live address. The transfer protocol and public availability of the S7PLUS 1.2.1 image remain unverified. No upgrade was initiated.

## What Remains Unverified

- Physical front LED display 12/24-hour switching and alarm-clock controls on the unit.
- Support for ULar mute switches on this subtype, their effect on RTSP audio, and any way to disable the physical microphone or camera sensor remotely.
- Subtype identification for `GetBatteryInfo` and SD-card recording format/management.
- Authenticated PPPP client commands and the purpose of open TCP ports 6008 and 8092.

Future notes added here should record only reproducible observations and verification methods. Keep serial numbers, local network details, camera snapshots, and raw captures outside this repository.
