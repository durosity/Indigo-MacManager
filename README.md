# MacManager for Indigo

A comprehensive macOS system management plugin for [Indigo Domotics](https://www.indigodomo.com/). MacManager exposes a wide range of macOS internals — CPU, memory, disk, applications, network, UPS, Time Machine, thermal pressure, and more — as Indigo devices, with triggers and actions for full home-automation integration.

Built and maintained by [Durosity](https://github.com/Durosity).

---

## Features at a glance

MacManager bundles **17 device types** covering most of what you might want to know about (or do to) a Mac running Indigo:

| Category | Devices |
|---|---|
| System | System Monitor, Battery Monitor, Power Adapter Monitor, Thermal Pressure Monitor, Caffeinate |
| Storage & backups | Volume Monitor, Time Machine Backup Monitor |
| Apps & processes | Application Monitor, Process Monitor |
| Network | Network Interface, WiFi Monitor, VPN Status Monitor, Internet Connectivity Monitor, Host Ping Monitor, Port/Service Reachability, Internet Speed Test |
| Hardware | UPS Monitor (NUT / apcupsd) |

Each device exposes meaningful Indigo states, ready to be used in triggers, action groups, control pages and HomeKit (via the HomeKit Bridge plugin) where applicable.

---

## Requirements

- **Indigo 2022.1 or later** (Server API 3.0+)
- **macOS 12 Monterey or later** (some features require newer versions, see notes below)
- Python 3 (bundled with Indigo)
- The `psutil` library — installed automatically by Indigo from the plugin's `requirements.txt`

Optional, depending on which devices you use:

- **UPS Monitor**: a running [NUT](https://networkupstools.org/) (Network UPS Tools) or [apcupsd](http://www.apcupsd.org/) daemon
- **Internet Speed Test**: macOS 12+ for `networkQuality` (default), or [Ookla speedtest CLI](https://www.speedtest.net/apps/cli) for the alternative method

---

## Installation

1. Download the latest `MacManager.indigoPlugin.*.zip` from the [Releases](https://github.com/durosity/Indigo-MacManager/releases) page.
2. Unzip — you should get a `MacManager.indigoplugin` bundle.
3. Double-click the bundle. Indigo will prompt you to install it.
4. Enable the plugin and create devices via **Indigo → New Device → Type → MacManager**.

---

## Device types

### System Monitor
Reports CPU, memory and disk usage for the Mac. Configurable update interval. Useful for triggering actions when load spikes, disks fill up, etc.

### Volume Monitor
Watches a specific mount point. Triggers `volumeMounted` / `volumeUnmounted` with optional delay (handy for ignoring transient unmounts during sleep/wake cycles). Includes actions to `ejectVolume`, `mountVolume`, and `cancelVolumeUnmountTriggers` (useful in pre-sleep automations).

### Application Monitor
Tracks whether a specific .app is running. Triggers on start/stop with optional delay. Actions: `launchApplication`, `quitApplication`, `restartApplication`.

### Process Monitor
Like Application Monitor but for arbitrary process names. Triggers on start/stop. Action: `killProcess`.

### Network Interface
Reports up/down status, IP, MAC address, and traffic stats for a named interface (`en0`, `utun3`, etc.). Triggers on interface up/down with optional delay/repeat.

### UPS Monitor
Reads a running NUT (`upsd`) or apcupsd server, or a UPS connected directly to the Mac (macOS built-in). Works with most consumer and prosumer UPS hardware.

**States (NUT and apcupsd):**
- Status: raw status, a readable status, and on/off flags for on battery, low battery, replace battery, output off, overload, on bypass and charging, plus voltage regulation (Trim/Boost)
- Battery: charge, runtime, battery voltage, battery date and age in years, and a battery-age warning ("Replace Battery After (years)" setting, default 4; 0 turns it off)
- Power: load %, input voltage (with min/max), input and output frequency, output voltage and current, last transfer reason
- Health: UPS temperature, self-test result and date, self-test failed flag
- Info: model, serial number, firmware, manufacturer
- Connection: `dataStale` and `commError`. If the server reports `DATA-STALE` or can't be reached, the device shows "Data Stale" / "No Data", keeps its last readings, and logs once when it starts and once when it clears

Not every UPS or driver reports every value; states the UPS doesn't provide are left blank.

**Triggers:** UPS On Battery (with delay/repeat), UPS Back On Mains, UPS Low Battery, UPS Battery Needs Replacing (UPS flag or battery age), UPS Overload, UPS Output Off, UPS Self-Test Failed, UPS Data Unavailable, UPS Data Restored.

**Actions:** Update UPS Now, plus (NUT only) Start Battery Self-Test, Start Front Panel Test and Reset Input Voltage Min/Max. The NUT actions need a NUT user with `instcmds` permission in `upsd.users`, entered in the device config. Commands that could cut power (load off, shutdown, calibrate, bypass) are deliberately not offered.

### Caffeinate
Wraps `caffeinate` to prevent your Mac sleeping. Toggle from Indigo, scenes or schedules. Detects when something else has already engaged caffeinate (external triggers).

### Battery Monitor
For MacBooks: battery percentage, time remaining, charging state, charge cycle count, and battery health.

### Power Adapter Monitor
Tracks whether the AC adapter is connected. Triggers on connect/disconnect — great for laptop-on-the-go automations.

### WiFi Network Monitor
SSID, BSSID, RSSI, channel and security type for the active Wi‑Fi connection. Triggers when the SSID changes.

### VPN Status Monitor
Detects whether one of macOS's configured VPN connections is active. Triggers on connect/disconnect.

### Internet Connectivity Monitor
Continuously pings a configurable list of targets (default `1.1.1.1, 8.8.8.8, 9.9.9.9`) to determine whether your internet connection is up, and looks up WAN IPv4 / IPv6 (via ipify, icanhazip or OpenDNS) plus LAN IPv4 / IPv6, the primary network interface, and the default gateway. Configurable failure threshold debounces flaky pings. Triggers: `internetOnline`, `internetOffline` (with delay/repeat), `wanIPChanged` (filterable by IP family — handy for dynamic-IP notifications).

### Host Ping Monitor
Pings a single specific host on its own schedule, with separate up/down hysteresis thresholds (e.g. 3 consecutive failures to declare down, 2 successes to declare up — so a single lucky reply doesn't bounce state). Tracks total checks, total failures and uptime percentage. Triggers: `hostUp`, `hostDown` (with delay/repeat). Actions: `forceHostPingCheck`, `resetHostPingStats`.

### Port/Service Reachability
TCP-level reachability check for `host:port`. Works on hostnames or IPs, IPv4 or IPv6 (via `getaddrinfo`). Captures `responseTimeMs`, `resolvedAddress` and `lastError`. Perfect for monitoring specific services like Plex (`32400`), the Indigo Web Server (`8176`), or your router admin interface.

### Internet Speed Test
Runs full upload/download speed tests with two backend options:

- **`networkQuality`** (default) — Apple's built-in tool. Reports throughput, idle/loaded latency, and **RPM responsiveness** (a measure of how the network behaves under load — high RPM = low bufferbloat).
- **Ookla speedtest** — install separately via Homebrew. Comparable to fast.com / speedtest.net results.

Configurable run interval (default every 6 hours — speed tests saturate the link for 15–30 seconds, so don't be tempted to run them more often than needed). Includes low-speed-threshold triggers and a manual `runSpeedTestNow` action. Runs in a background thread so it never blocks other devices.

### Time Machine Backup Monitor
Reads `tmutil status`, `tmutil latestbackup` and `tmutil destinationinfo`. Tracks running state, percent complete, current phase, last backup time, hours since last backup, staleness flag (configurable threshold, default 48 hours), backup destination name and availability. Triggers: `timeMachineStarted`, `timeMachineFinished`, `timeMachineStale`. Actions: `timeMachineStartBackup`, `timeMachineStopBackup`.

### Thermal Pressure Monitor
Reads thermal pressure level and CPU speed limit percentage from `pmset -g therm`. Tells you when macOS is throttling the CPU due to heat — useful for catching sustained high load before it shows up as performance problems elsewhere. The pressure level is one of `Nominal` (no throttling), `Moderate` (75-99% CPU), `Heavy` (50-74%), or `Trapping` (severe). Configurable warning threshold with `thermalWarning` / `thermalNormal` triggers. No special permissions required.

---

## SQL Logger history (v1.6.3+)

Several MacManager devices update states on every poll (counters, timestamps, CPU and memory figures). With Indigo's SQL Logger enabled, each of those updates writes a history row, which can grow `indigo_history.sqlite` very quickly.

From v1.6.3, MacManager sets each device's `sqlLoggerIgnoreStates` property when the device starts, so SQL Logger skips the noisy states. If only ignored states change, SQL Logger writes no row at all. The property is only written when it needs to change, and existing history is not removed.

Each affected device type has an opt-in checkbox at the bottom of its config, **off by default**:

| Device | Default (box off) | Box on |
|---|---|---|
| System Monitor | Nothing recorded | Metrics recorded; `displayStatus`, `uptimeHours` ignored |
| Application Monitor | Running/stopped and PID only (`cpuPercent`, `memoryMB`, `displayStatus` ignored) | CPU and memory recorded too |
| Network Interface | Up/down, errors and drops only | `sentMBps` / `recvMBps` recorded too (cumulative totals and packet counters always ignored) |
| Host Ping Monitor | Up/down, failed pings and packet loss only | `latencyMs` recorded too (`uptimePercent`, `consecutiveSuccesses`, `totalChecks`, `lastUpTime`, `displayStatus` always ignored) |
| UPS Monitor (v1.6.4+) | Status, charge, flags and alerts only (load, voltages, frequencies, temperature, runtime, battery age, `timeRemaining`, `displayStatus` ignored) | Load, voltages, frequencies, temperature, runtime and battery age recorded too |

---

## Global actions

Beyond the per-device actions noted above, MacManager provides system-wide actions:

- **Sleep System** / **Restart System** / **Shutdown System**
- **Lock Screen**
- **Set System Volume** / **Mute/Unmute System**
- **Run Shell Command** — execute arbitrary shell commands from Indigo
- **Read Clipboard to Variable** — capture clipboard contents into an Indigo variable
- **Backup Indigo Database** — trigger an Indigo backup on demand

---

## Architecture notes

A few design decisions that may be relevant if you're contributing or extending:

- **Event-driven where possible**, polled where necessary. Update intervals are per-device and tunable in the device config.
- **Sensor relay devices** for boolean/online-style monitors so they work cleanly with the HomeKit Bridge plugin (online = closed contact, offline = open contact).
- **Background thread for speed tests** — they take 15–30 seconds and would otherwise block other device updates.
- **Absolute paths** for system tools like `/sbin/ping`, `/sbin/route`, `/usr/bin/networkQuality` because Indigo's plugin host PATH doesn't reliably include `/sbin`.
- **Debounced state transitions** for online/offline-style sensors via configurable failure thresholds — single dropped packets don't bounce state.
- **Clean shutdown** with per-device tracker cleanup in `deviceStopComm`.

---

## Permissions and security

Some functionality requires elevated privileges:

| Feature | Requirement |
|---|---|
| Sleep/restart/shutdown | macOS may show permission prompts on first use |
| Caffeinate | None — runs as the Indigo user |
| `Run Shell Command` | Runs as the user that owns the Indigo process |

---

## Contributing

Issues, feature requests and pull requests are welcome at [github.com/durosity/Indigo-MacManager](https://github.com/durosity/Indigo-MacManager).

When opening an issue, please include:

1. macOS version and Mac model (Intel / Apple Silicon)
2. Indigo version
3. MacManager plugin version
4. A device dump (right-click device → **Copy Device Info to Clipboard**) for any device that's misbehaving
5. The Indigo log output with **debug logging enabled** on the plugin

---

## Changelog

### v1.6.6
- UPS Monitor: fixed false "on battery" alerts and triggers. APC units briefly report `DISCHRG` while still on mains during their battery top-up cycle; only the `OB` flag now counts as on battery, and `DISCHRG` on its own shows as "Discharging" in the readable status.

### v1.6.5
- Fixed 12 actions that did nothing because they weren't wired to their handlers (Indigo logged "plugin does not have a <CallbackMethod> specified"): Restart Application, Kill Process, Eject Volume, Mount Volume, Sleep, Restart, Shut Down, Run Shell Command, Set System Volume, Mute, Lock Screen, Read Clipboard.

### v1.6.4
- UPS Monitor: many new states from NUT and apcupsd (status flags, load, voltages, frequency, temperature, battery date/age, self-test result, last transfer reason, model/serial/firmware).
- UPS Monitor: new triggers (on battery, back on mains, low battery, battery needs replacing, overload, output off, self-test failed, data unavailable, data restored).
- UPS Monitor: new actions (update now; NUT battery self-test, front panel test, reset input min/max).
- UPS Monitor: `DATA-STALE` and connection errors are logged once per episode instead of every poll; the device shows "Data Stale" / "No Data" and keeps its last readings.
- UPS Monitor: status `OFF` (output switched off) is now shown as "Output Off" instead of "Online".
- UPS Monitor: low-battery warning logged once when it starts, not every poll.
- UPS Monitor: SQL Logger opt-in checkbox, matching the other device types.
- apcupsd: rewrote the network reader to handle apcupsd's record format correctly.
- All devices: existing devices now pick up newly added states automatically when they start.
- Info.plist `CFBundleVersion` fixed at 1.0.0 for the Indigo Plugin Store.

### v1.6.3
- SQL Logger history reduction: noisy states on System Monitor, Application Monitor, Network Interface and Host Ping Monitor are excluded from SQL Logger via `sqlLoggerIgnoreStates`, with per-device opt-in checkboxes (see above).
- Plugin URL in Info.plist now points at this repository.

---

## Licence

Released under the [MIT Licence](LICENSE).

---

## Acknowledgements

- Built on [Indigo Domotics](https://www.indigodomo.com/) by Perceptive Automation
- Uses [psutil](https://github.com/giampaolo/psutil) for cross-platform system metrics
- macOS's `networkQuality` speed test methodology is documented in [IETF draft-ietf-ippm-responsiveness](https://datatracker.ietf.org/doc/draft-ietf-ippm-responsiveness/)
