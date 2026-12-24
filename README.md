# SaunaBar

Check a Nootka sauna from the macOS menu bar, start a timed session and get a text when it’s warming up. The Mac talks directly to Nootka, keeps a local SQLite history and estimates when the temperature will reach 80°C. The official app can stay closed.

![SaunaBar showing an example heating curve and a choice of Off, iMessage and Twilio SMS](docs/saunabar.png)

*Example readings. SaunaBar is an independent project for accounts with one owned sauna. It uses an unofficial API that can change.*

## Install on your Mac

You need macOS 14 or newer, Apple’s Command Line Tools, and an internet connection. The installer compiles a local copy of the app. It uses Apple’s Python 3 and the standard library. The core app needs no Homebrew, Node.js or AI service.

1. If needed, run `xcode-select --install` in Terminal and finish installing the tools.
2. Download and extract the [latest source release](https://github.com/lukec/saunabar/releases/latest), then double-click **Install.command**. You can also run `/usr/bin/python3 -B install.py` from the extracted folder.
3. Click the thermometer in the menu bar, choose **Connect to Nootka** and enter your own account details. The session is stored in Keychain. If ordinary sign-in fails, **Reset by email** changes your Nootka password and may sign out other devices.
4. Open **Settings → Delivery**. Alerts start off on new installs. Choose your channel and save. Open Delivery again and click **Send test message** to check the receiving device. Testing never starts the heater.

The build is signed locally on your Mac. This is a source release, without a notarized download. Installing again preserves history, login and alert settings. Run the installer while the sauna is idle.

### Install with an agent

Point a local coding agent at [the SaunaBar skill](.agents/skills/saunabar/SKILL.md) in this checkout. An example request is “Use the SaunaBar skill to install the app, preserve my alert settings and verify a fresh temperature. Leave the heater alone.” The monitor works independently after installation.

### Apple Home and Siri

Follow the [Apple Home setup guide](homekit/README.md) to add a **Sauna** switch and a temperature sensor. This optional feature uses Node.js and Homebridge’s HomeKit library. Run `make homekit` to install or update it, then open **Settings → Apple Home** in SaunaBar. Pairing enables temperature readings and stop requests. A separate switch on the Mac permits starts at 85°C for 60 minutes. This also allows starts from other Home members, scenes and automations.

**Seeing “No Response”?** A command may still take effect. Check the heater before retrying. SaunaBar keeps checking for confirmation for up to 90 seconds after a HomeKit command. [Read the timing study](docs/timing.md) for the measured delays and what happened when we closed the iPhone app.

## Choose where alerts go

| Channel | Setup | What to expect |
| --- | --- | --- |
| Off | No account needed for alerts | Recording and estimates continue. |
| iMessage | Sign in to Messages on the Mac. Use an iMessage phone number with country code or an Apple Account email. | Allow SaunaBar to control Messages when prompted. A successful submission doesn’t confirm delivery. Self-messages may arrive silently. |
| Twilio SMS | Enter the destination, Account SID, Auth Token and an SMS-capable Twilio sender. Include `+` and country code for both numbers. | SaunaBar verifies the sender before saving credentials in Keychain. [Twilio messaging charges](https://www.twilio.com/en-us/sms/pricing) apply. |

Only the chosen channel sends. Switching discards pending alerts from the previous configuration. There’s no automatic fallback or retry after an uncertain send. If you decline the Messages prompt, review **System Settings → Privacy & Security → Automation**. Local rebuilds may require permission again.

The first alert waits for a controller report showing **more than two minutes** of activity. Short sessions without a qualifying active report stay silent.

- While the sauna warms toward a target above 80°C, another estimate goes out about **every five minutes** after the first alert. Each update waits for a fresh controller report. Missed updates don't pile up.
- The first active reading **at or above 80°C** triggers one **SAUNA READY** message per visit with the temperature, time and elapsed warm-up, including any pauses. That ends estimates for the visit. The actual crossing can occur between reports. A visit first seen at or above 80°C gets the ordinary start alert without an invented warm-up time.
- SaunaBar queues **SAUNA OFF** as soon as the controller reports a stop. If a run targeting at least 80°C ends before the visit reaches that temperature, the message flags the interruption and shows the highest reading.

### Visits and timer restarts

The **Visits** menu and `sauna history` group heater runs separated by **five minutes or less**. This also applies to existing records. Each visit shows total on-time, peak temperature and estimated cost. The app adds the energy and cost of each run using the settings in effect for that run. Time spent off adds no energy or cost. Stop times come from controller reports and can be approximate.

If you restart after an OFF alert, the next ON alert says **Resumed**. The next OFF gives the cumulative visit totals. If the Mac already sees the restart before it can send OFF, it continues the existing alerts. The heater timer and Apple Home switch always reflect the individual run. SaunaBar never restarts the heater automatically.

### When will it be hot?

SaunaBar predicts the **first controller reading at or above 80°C**, the same event that triggers READY. Some runs report 76 then 80°C, others 78 then 82°C. The estimate accounts for those steps. Repeated readings at the same temperature don't move the forecast later every minute.

The first estimate uses up to five completed warm-ups. For cabin starts within 8°C, SaunaBar compares how long past visits took after the same temperature rise. If the controller changes the timer mid-visit, the forecast keeps the earlier readings and checks the new deadline.

Without a comparable start, the first text gives a **rough guess** based on the average time per degree in past runs. With no usable history, it assumes 1.5°C per minute. As a warm restart progresses, SaunaBar compares the time spent covering the same temperature range in earlier runs and adjusts for today's pace.

Once there are enough readings, SaunaBar fits a curve that allows each degree to take longer as the cabin heats up. It blends that curve with comparable runs, giving the live readings more weight over time. If several curves fit but disagree by more than ten minutes, the earlier method still supplies a best guess. A stall, drop or controller fault can suspend the estimate. Forecasts never change the timer or heater.

### Optional outdoor temperature

Use `sauna weather LATITUDE LONGITUDE` with nearby city coordinates to enable outdoor estimates. This is off by default. **Visits** shows the starting cabin temperature alongside the area's estimated outdoor temperature. A sauna can still be warm from an earlier visit on a cold day.

SaunaBar prefers visits within 6°C of today's outdoor temperature among similar cabin starts. If there are no such visits or the weather is unavailable, it uses the cabin history alone. The 6°C window is a heuristic. The app learns seasonal differences from recorded visits.

The monitor requests hourly air temperatures from [Open-Meteo](https://open-meteo.com/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The [free API is for noncommercial use](https://open-meteo.com/en/terms). It receives the coordinates rounded to two decimal places and standard weather query parameters. Sauna readings and session times stay out of those requests. The first request includes the previous 14 days. SQLite keeps the hourly estimates locally. SaunaBar uses the hour of the visit start or the preceding hour and refreshes after alert delivery. Turning weather off stops lookups and matching while retaining the local cache.

## Terminal

The executable is `~/bin/sauna`. Use its full path if `~/bin` isn’t on your PATH.

```sh
sauna status           # Query the controller
sauna snapshot         # Last local result, no network request
sauna history          # Recent visits, including any active visit through its last report
sauna history --runs   # Original controller sessions as JSON
sauna weather          # Show the cached outdoor estimate
sauna weather LAT LON  # Enable using city latitude and longitude in decimal degrees
sauna weather off      # Disable weather lookups and matching
sauna power            # Show the heater rating used for estimates
sauna power 7.5        # Assume a 7.5 kW heater for future sessions
sauna power default    # Return to the 9 kW default
sauna alerts           # Show the selected channel
sauna alerts imessage  # Configure interactively
sauna alerts twilio    # Configure with hidden prompts
sauna alerts test      # Send one test to the saved destination
sauna alerts off       # Mute future alerts
```

To import existing environment variables once, set `SAUNABAR_TO`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM_NUMBER` through your secret manager, then run `sauna alerts twilio --from-env`. The monitor uses Keychain thereafter. Keep credentials out of shell history and the repository.

### Heater controls

**Check the sauna and heater are clear before starting.** The menu asks for confirmation. The CLI acts immediately.

| Command | Action |
| --- | --- |
| `sauna start 85 60` | Start at 85°C for 60 minutes. These are also the defaults. |
| `sauna stop` | Request shutdown and check for a new idle report. |

The accepted inputs are 30–90°C and 15–60 minutes. Controller support can vary. Start requires a recent idle report, no reported fault and a matching owned device. A successful HTTP response alone doesn’t confirm heating or shutdown. If confirmation times out, check the sauna directly before retrying. Polling and messages never start the heater. Alerts depend on network and controller reports, so always check the heater if uncertain.

## How it runs

- A user LaunchAgent checks status every minute, including while idle, to catch sessions started elsewhere. SQLite retains samples every 15 minutes idle, every minute during a session, and at significant transitions. Controller reports can lag. Keep the Mac awake, the user signed in and Keychain available. Closing the menu leaves the monitor running.
- Set **Settings → Energy estimate → Heater rating** in kW and click **Save**. The default is 9 kW. [Nootka lists 7.5 and 9 kW models](https://nootkasaunas.com/pages/faqs). At an assumed 80% duty cycle, these use about 6 and 7.2 kWh respectively in one hour. Changing the estimate has no effect on heating. Each session keeps the rating saved when it was first observed. Older sessions retain their original 2.5 kW assumption.
- The default energy price is 0.1408 CAD/kWh, based on [BC Hydro Tier 2](https://app.bchydro.com/accounts-billing/rates-energy-use/electricity-rates/residential-rates/tiered.html). Change the `rate` value in local settings for a different energy price. [Time-of-day pricing](https://app.bchydro.com/accounts-billing/rates-energy-use/electricity-rates/residential-rates/time-of-day.html) is optional and uses Mac local time. Costs exclude taxes and fixed charges.
- Settings, recipients, outgoing alert text, readings and session history stay under `~/Library/Application Support/SaunaBar/`. Protect that folder. Session and Twilio secrets are stored separately in Keychain. Nootka receives API requests. The selected messaging service receives the message and destination.
- The app is installed in `~/Applications/SaunaBar.app`. The jobs are `local.saunabar.menu` and `local.saunabar.monitor` in `~/Library/LaunchAgents/`. The monitor uses the installed copy of the code, so the source folder can be moved after installation.

## Stop or remove

Stopping the monitor does **not** shut off an active sauna. Verify the heater is off first. If you installed the Apple Home accessory, remove Sauna in Home and run `make homekit-off` from the source folder before removing SaunaBar.

```sh
launchctl bootout "gui/$(id -u)/local.saunabar.monitor"
launchctl bootout "gui/$(id -u)/local.saunabar.menu"
```

Move the two corresponding LaunchAgent plist files, the SaunaBar app and `~/bin/sauna` to Trash to prevent restart at login. The history folder can be kept or backed up. To remove saved sessions, delete the `local.saunabar.v1` and `local.saunabar.sms.v1` entries in Keychain Access.

## Development

`make test` runs offline tests with simulated data. `make check` also builds a temporary signed app, compiles the Messages script and exercises its argument handling without sending. `make install` installs the current checkout. `make package` creates a source ZIP from the committed Git tree and prints its SHA-256 digest.

The SwiftUI front end calls the Python CLI. The monitor and CLI share a local outbox. The iMessage option launches a short-lived instance of the signed app to talk to Messages using Apple events. The CLI never reads incoming messages. The API client draws on [John Vert’s Nootka protocol notes](https://github.com/jvert/nootka-home-assistant/blob/main/docs/protocol.md).

## License

SaunaBar is available under the [MIT License](LICENSE).
