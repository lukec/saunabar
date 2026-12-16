# SaunaBar with Apple Home

The optional accessory presents a **Sauna** switch and a **Sauna Temperature** sensor. It runs on the Mac using [Homebridge’s HAP-NodeJS library](https://github.com/homebridge/HAP-NodeJS). It needs no Homebridge server or AI subscription. The Mac still needs the internet for the Nootka API. This is an independent, uncertified accessory.

## Install and pair

1. Install [SaunaBar](../README.md) and connect your own Nootka account. Check `~/bin/sauna status` for a valid idle API reading with no pending start. Keep your Mac awake and logged in.
2. Install Node.js 22.12 or later in the 22 series, 24 or 26 with npm. From the release or checkout root, run `make homekit` as the logged-in user. This installs the app, fetches the locked npm dependencies, runs the accessory tests and loads the per-user job. Repeat this command to upgrade both parts.
3. On the Mac, open **SaunaBar → Settings → Apple Home**. Allow SaunaBar access to the local network if prompted. Wait for **Ready to pair** and click **Show pairing code**. Keep the QR and PIN private.
4. On an iPhone on the same network, open [Home → + → Add Accessory](https://support.apple.com/en-sg/104998). Scan the QR on the Mac or enter the eight digits manually. You may see an uncertified accessory notice. Choose a room and keep the switch name **Sauna**.
5. Check for **Sauna is paired** on the Mac. Compare the temperature with SaunaBar and check the switch state without changing it. Try “Hey Siri, is the sauna on?” [Apple’s Siri guide](https://support.apple.com/en-gb/105027) covers naming and rooms. Access away from home depends on your Apple Home configuration.

## Decide who can start heating

**Starts are disabled by default.** Pairing allows reading the temperature and requesting a stop. To let Apple Home start the heater, enable **Allow starts from Apple Home** in SaunaBar. Turning this permission off blocks future starts and leaves any current session running.

An On command requests **85°C for 60 minutes**. The switch represents an active session, including thermostat cycles when the heating element is off. Another On during that session won’t extend it. Off requests a stop. There is no temperature or timer slider.

Apple Home sends the same switch command for Siri, taps, household members, scenes and automations. There is no voice-only restriction or Mac confirmation. Check your Home sharing and avoid putting the heater in scenes or automations. **Check the room and heater before each start** as described in [Nootka’s heater manual](https://cdn.shopify.com/s/files/1/0851/3162/4767/files/HeaterManualDec19.pdf?v=20260515#page=10). Leave starts disabled when you can’t control who might issue the command.

When the room is clear and you intend to heat, say “Hey Siri, turn on the sauna.” To stop, say “Hey Siri, turn off the sauna.” Check the actual controller state. A timeout or “No Response” can occur after Nootka received a command. Check the heater directly before retrying. The Mac, network and voice control are not emergency shutoffs.

## Troubleshooting and removal

In one test the cloud accepted On in under a second and the controller recorded the start about 45 seconds later. [The timing study](../docs/timing.md) explains why a timeout can precede a successful start. To update an existing accessory, run `make homekit` from the new release while idle. Your pairing and start preference are preserved.

- Run `make homekit-check` to check the installed job, pairing status, temperature and local Bonjour resolution without printing any codes. Resolution on the Mac alone cannot prove the iPhone can reach it. The check also shows the most recent Home start and stop times when available. “Accepted” means Nootka returned success. “Confirmed” means SaunaBar saw the matching controller report. Times are measured from receipt on the Mac.
- Off can interrupt a start that’s waiting for controller confirmation. Multiple Off taps during the same request share one command. A cached idle reading alone never dismisses an Off request. If shutdown remains unconfirmed, new starts are blocked for at least the first minute after the stop request. Always check the controller before another start.

- If discovery stalls, check **System Settings → Privacy & Security → Local Network** for SaunaBar. macOS may also identify the runtime as Node. Confirm your phone and the Mac can reach one another over Bonjour, with no guest Wi-Fi isolation. After granting access, reopen the panel. If needed, while idle run `launchctl kickstart -k "gui/$(id -u)/local.saunabar.homekit"` to restart discovery.
- The accessory advertises on a private IPv4 LAN. HAP-NodeJS listens on the Mac’s IPv4 interfaces. Keep it behind your firewall and do not forward a port. Pairing keys, PIN and the start preference live in the private `~/Library/Application Support/SaunaBar/HomeKit` directory. Never post that folder, even to troubleshoot.
- Stale, invalid and faulted readings cause a communication error. A start requires an active pairing, local permission, a fresh idle state and a successful owner check. The request expires after five seconds if it hasn’t been sent. SaunaBar allows eight seconds for the HomeKit response. If confirmation takes longer, Home may show “No Response.” After dispatch, SaunaBar checks for a fresh controller report about every two seconds for up to 90 seconds, sending the updated switch state to Home when confirmed. A newer command, rate limit or repeated read failures end the fast checks. It never retries the heater command automatically.
- To remove the accessory, first turn off the start permission and remove Sauna in Home while the Mac is online. Then run `make homekit-off` from the source root. This unloads the accessory and clears the start permission. It preserves local pairing data and leaves the monitor, alerts and any current heating session alone.
- For development run `npm --prefix homekit ci --ignore-scripts` and `npm --prefix homekit test` alongside `make check`. These tests use simulated commands and never send a heater command.
