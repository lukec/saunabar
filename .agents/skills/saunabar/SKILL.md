---
name: saunabar
description: Install, update, verify or troubleshoot SaunaBar on macOS for a Nootka sauna, including iMessage, Twilio and the optional Apple Home accessory. Use for SaunaBar setup and diagnostics, including requests to check a sauna reading. Installation and testing do not authorize heating.
---

# SaunaBar

Work from the checkout containing this file. The [project guide](../../../README.md) covers setup, alert options, pricing and removal. If given only a GitHub URL, use the requested repository or release and check its identity before running the installer. Keep local changes intact.

## Install or update

- Check macOS 14 or newer, Apple Command Line Tools, `/usr/bin/python3` and `xcrun --find swiftc`. Run `make check` from the repo root. It builds an isolated test app without contacting a heater.
- For an upgrade, check `~/bin/sauna status`. Defer an upgrade if the session is active, scheduled or a start is pending. Preserve the database, Keychain and preferences. Do not stop somebody's session to install an update.
- Run `make install` as the logged-in Mac user. It installs copies of the code and two login jobs. Editing the checkout alone will not update them.
- If sign-in is needed, have the owner use **Connect to Nootka** in the menu bar app. Reset by email changes their account password and requires their explicit decision. Never request passwords, tokens, setup codes or private configuration in chat. Avoid printing Keychain items, full settings, raw API responses or HomeKit pairing material.

## Verify

- Run `~/bin/sauna status`. Report the temperature, session phase and controller report time only when `api` and `valid` are true. Distinguish a stale reading or pending start from a confirmed idle controller.
- Check `~/bin/sauna snapshot` again after a minute. Its `checked` timestamp should advance without manual refresh. For launch problems, check the state and exit status of `local.saunabar.menu` and `local.saunabar.monitor` with `launchctl print` in the current GUI domain. Idle samples are saved every 15 minutes.
- Check `~/bin/sauna alerts`. Preserve the existing provider unless asked to change it. Configure under **Settings → Delivery**. Prefer the private form or hidden prompts over putting credentials in arguments. Only send a test when the owner wants a message to the saved destination. Self-addressed iMessages can be silent.
- For Apple Home, follow [the HomeKit guide](../../../homekit/README.md). Install it only when requested. Leave pairing and the choice to enable remote starts with the owner. Never expose a pairing QR or PIN in a screenshot, response or log. Run `make homekit-check` to verify accessory health and local Bonjour discovery without toggling the switch. Report iPhone pairing and live Siri operation separately. Discovery alone proves neither.

## Control boundary

Use simulated tests for start and stop. A live heater command requires an explicit request for that action. Before a real start, confirm the owner has checked the sauna is safe and the target and duration are understood. A request to install, pair, test Siri or troubleshoot is insufficient. Do not start from a schedule, incoming text or a restored state. Never retry an ambiguous control automatically. If confirmation fails, report the uncertainty and check status before any further action.
