# Instructions for AI Agents

This repository lets an agent set and check the video clock of an S7PLUS alarm-clock camera over the local network, without the manufacturer's app. Use this file as the runbook. The [README](README.md) has the full command reference and Wi-Fi setup; [docs/observations.md](docs/observations.md) has the protocol evidence.

## Know What Is Possible

| The user wants | Answer |
| --- | --- |
| Correct time in the video image | Yes. Follow [Set the Clock](#set-the-clock). |
| Correct time on the front LED display | Not verified. The script sets and reads the video clock only. Tell the user this and ask them to look at the display. |
| Another time zone | Yes, for zones currently at UTC+0, UTC+1, or UTC+2. Pass `--timezone` on every run. Other offsets are rejected. If the zone leaves this range in summer, such as `Europe/Athens` at UTC+3, tell the user that the clock cannot show local time during that period. |
| Keep the time correct automatically | Yes. Follow [Keep It Correct](#keep-it-correct). |
| Connect the clock to Wi-Fi | Yes, through its web console. Follow [Connect to Wi-Fi](#connect-to-wi-fi). |
| Watch or record video | Yes, over RTSP: `rtsp://<ip>:554/`. The stream includes audio; add `-map 0:v:0 -an` in `ffmpeg` to record without it. |
| Switch the front LED display between 12 and 24 hours | No known way without the app. The video clock is already 24-hour. |
| Read battery or charging state | No known way without the app. |
| Set the alarm, or turn off the microphone or camera | No known way without the app. |

For the last three rows, say so instead of experimenting. What has been tried is in the observations.

## Work Autonomously

The user's request is your approval for the whole task. Carry it through to a verified result without asking before each step. Report what you changed at the end.

Do these without asking:

- Find the clock on the user's local network. If you do not know its serial number yet, look in the router's device list or probe TCP port 8090 on the local subnet, then run `--identify` on each match. `--discover` works only with a known serial number.
- Read its serial number with `--identify` and use it in later commands. If several devices match and nothing tells them apart, ask which one is the clock.
- Write the time and time zone, repeat a failed sync, and check the result.
- Change the clock's Wi-Fi or network settings when the task needs it.
- Install missing prerequisites such as `tzdata`.
- Schedule `sync_osd.py` when the user wants the time to stay correct, as described in [Keep It Correct](#keep-it-correct).
- Change and test the code in this repository.

Stop only for these:

- **You need something only the user has:** a password they have not given you, or a physical action such as plugging the clock in or holding its reset button. Ask for everything you need in one message, and continue with the rest meanwhile.
- **The step is hard to undo and was not requested:** uploading firmware, which can make the clock unusable, or a factory reset, which erases its Wi-Fi settings.

If the user asks only to check or explain something, do not change the device.

Always:

- Work only on the user's own device. Never remove or bypass the serial check, because it prevents writing to another camera.
- Keep passwords, serial numbers, MAC and IP addresses, Wi-Fi names, snapshots, and recordings out of commits, issues, and requests to outside services.

## Set the Clock

Requires Python 3.9+ on macOS or Linux, on the same network as the clock. There is nothing to install. Run from the repository root and replace the example values.

```sh
python3 -I sync_osd.py 192.0.2.10 --identify
python3 -I sync_osd.py 192.0.2.10 --serial SERIAL --check
python3 -I sync_osd.py 192.0.2.10 --serial SERIAL
python3 -I sync_osd.py 192.0.2.10 --serial SERIAL --check
```

The third command writes only if the clock is wrong, so it is safe to run in either case.

The default zone is `Europe/Prague`. If the user lives elsewhere, add `--timezone` to every command except `--identify`; otherwise the script sets Prague time.

The task is done when the sync exits with `0` and the `--check` after it also exits with `0`. Report the time it printed. If the sync exits with `2`, run it again even if `--check` returns `0`: the device may be partly changed, and `--check` does not detect an unfinished `NTP` request.

| Command | Exit code and output |
| --- | --- |
| `--identify` | `0` and the serial number |
| `--check` | `0`: clock is within 10 seconds and the zone rule matches. `1`: it needs a sync; this is a result, not a failure. Both print the camera time and the expected time. |
| sync | `0` with no output: already correct, nothing written. `0` with `OSD <before> -> <after>`: corrected, or an unfinished `NTP` request was completed, and read back. |
| any | `2`: bad arguments, or an error on stderr. Errors after argument parsing start with `S7PLUS:`. |

The camera time printed by `--check` is the local time shown in the video. The zone rules are `UTC0` (UTC+0), `CET-1` (UTC+1), and `CEST-2` (UTC+2); the sign is reversed by POSIX convention. `CET-1` is also used for other places at UTC+1, such as London in summer.

### When It Fails

| Symptom | Next step |
| --- | --- |
| Timeout, connection refused, or no route to host | Check that this computer is on the clock's network and that your sandbox or the operating system allows local-network access. DHCP may also have changed the address. If you know the serial number, repeat the same command with `--discover` added, keeping `--check` and `--timezone`. Otherwise find the address as described above. |
| `Camera serial number does not match` | Another device has this address. Do not switch to its serial. Repeat the same command with the original serial and `--discover` added. |
| `No camera with the configured serial replied` | The clock is off, on another network, or multicast is blocked. Look in the router's device list or probe port 8090 on the local network. If the clock is not there, ask the user to check its power. |
| `Camera did not retain the corrected clock and zone` | Run the sync once more. If it fails again, stop and report the message. |
| `No time zone found with key` | Check the spelling of the zone name. If `--preview 2027-01-15T12:00:00Z` fails with the default zone too, install the system `tzdata` package. |
| Permission error for `.local/state/s7plus-clock` | A sync keeps its recovery state there. Allow that path in your sandbox. |
| Right after a clock change the time is one hour off | Expected: the firmware does not switch to or from summer time by itself. Run the sync again. |

## Keep It Correct

The clock keeps time by itself, but it does not switch to or from summer time. An hourly run fixes that and also retries after a failed run. It writes nothing when the clock is right.

1. Put the repository in a permanent folder. On macOS avoid `Desktop`, `Documents`, and `Downloads`, which scheduled jobs may not be allowed to read.
2. Use a computer that is on the clock's network. Check for an existing job first, so that two jobs do not set different zones.
3. Schedule this command once an hour, with absolute paths:

   ```sh
   /path/to/python3 -I /path/to/sync_osd.py 192.0.2.10 --serial SERIAL --discover --timezone Europe/Prague
   ```

   Use a user LaunchAgent with `StartInterval` on macOS, or `cron` or a systemd user timer on Linux. Send its output to a log file outside the repository. `--discover` keeps the job working when DHCP changes the address.
4. Run the job once through the scheduler, not only by hand. Exit code `0` with an empty log is success: the clock was already right.
5. Tell the user where the job and its log are, and how to remove the job.

## Connect to Wi-Fi

Follow the [Wi-Fi steps in the README](README.md#connecting-the-clock-to-wi-fi-without-the-app). Before you start, tell the user:

- The computer must join the clock's own network, which has no internet access. If you run in the cloud or need the internet, you will lose your connection. Provide a second connection first, such as a phone over USB, or give the user all the steps in advance.
- The clock supports only 2.4 GHz Wi-Fi.
- You need the label password, the home Wi-Fi password, and a new console password that the first login requires (6 to 30 characters from `0-9 a-z A-Z`). Use them if the user has provided them; otherwise ask for all of them at once or let the user type them into the console.

## Change the Code

- `sync_osd.py` is the whole tool and uses only the standard library. `set-timezone.xml` is the NTP request template that it loads. Keep both files together.
- Run the tests before and after a change. They use a fake device on loopback and need no camera:

  ```sh
  python3 -I -m unittest discover -s . -p 'test_*.py'
  ```

- These firmware quirks are intentional in the code. Do not "fix" them without evidence from a real device:
  - `UTCDateTime` holds the displayed local time, not UTC. `LocalDateTime` adds the offset twice.
  - The device reports `Manual` even after an `NTP` request.
  - A write is `Manual` with the local time, followed by `NTP` with the same fixed zone rule.
  - Only `UTC0`, `CET-1`, and `CEST-2` are written. Rules with automatic summer time did not work reliably.
- Record new findings in `docs/observations.md` with how they were verified, and state what remains unverified.
