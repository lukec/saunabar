# Why can Apple Home show “No Response” while the sauna is heating?

In one test, Nootka accepted a start in **0.59 seconds**. The controller recorded the session start **45 seconds** after the command. By then Apple Home had timed out, and the original SaunaBar code had stopped checking. The Mac’s next ordinary check missed the change by a few seconds. The accessory finally showed On about **102 seconds** after the request.

**A timeout leaves the outcome unknown.** Check the heater and controller before trying again. Never assume an Off request succeeded because the switch moved.

## What changed in SaunaBar 1.3.1

SaunaBar sends a HomeKit command once. It allows eight seconds for the HomeKit response. If the controller takes longer, Apple Home may show “No Response” while the Mac keeps checking in the background.

- After a HomeKit start, the Mac reads the state about every two seconds for up to 90 seconds. Off gets a few quicker checks first. Only the reads repeat.
- A matching, fresh controller report updates the switch, even if the original HomeKit request timed out. Off can interrupt a pending start confirmation.
- A newer command, a rate limit or three consecutive read failures end the fast checks. The normal one-minute monitor continues.
- The menu and CLI keep their shorter foreground waits. This change affects how soon Home learns about a change. It cannot make the heater respond faster.

Run `make homekit-check` from the checkout to see the last Home command timings on your Mac. “Accepted” means the cloud returned success. “Confirmed” means SaunaBar observed the matching controller report. Neither measures the exact instant the relay clicked.

See the [HomeKit setup guide](../homekit/README.md), [confirmation loop](../sauna.py) and [offline tests](../test_saunabar.py).

## What we measured

These are observations from **one early Nootka sauna** in December 2026. A 90-minute study on a Mac mini included a supervised iPhone trial and a later HomeKit session. We also used the preceding HomeKit session as a baseline. The observer only read state. The owner controlled the heater.

All delays below start when the Mac received an Apple Home command. The controller reports whole seconds on its own clock, so its offsets are approximate. We didn’t independently synchronize the clocks.

| Command | Cloud accepted | Controller recorded change | SaunaBar confirmed |
| --- | ---: | ---: | ---: |
| Earlier HomeKit On | 0.59 s | ~45 s | Fast checks ended at 31.71 s |
| Earlier HomeKit Off | 3.03 s | ~6 s | 9.23 s |
| Apple Home Off during the iPhone trial | 0.97 s | ~5 s | 7.29 s |
| Later HomeKit On | 0.56 s | ~25 s | 28.69 s |
| Later HomeKit Off | 0.79 s | ~5 s | 8.93 s |

The later live start confirmed within the old window too. To test the longer wait, we replayed the delayed case with a simulated controller. It reported a start at 45 seconds, the Mac confirmed it at 46 seconds, and the test counted exactly one start request.

### How often did fresh data arrive?

The median extra API read took **116 milliseconds**. Most reads returned a timestamp we’d already seen. Counting each distinct controller timestamp once revealed two patterns.

| Observation | Result |
| --- | --- |
| Successive fast reports, excluding session transitions | 11 of 13 gaps were 59 seconds. The others were 51 and 68 seconds. |
| Last fast report after Off, across three sessions | 4 min 37 s, 4 min 49 s and 5 min 9 s |
| Long idle gaps | All 13 were exactly 310 seconds (5 min 10 s). |
| Predicted idle timestamps | Five matched to the second. A new session interrupted the remaining three predictions. |

The Mac alternated ordinary one-minute monitoring with extra reads spaced 12–18 seconds apart. We also sampled about every two seconds during the supervised phone trial. Comparing whole, uninterrupted idle intervals within each sampling mode gave the same 310-second median with extra reads and without them. The comparison was small, with five and two eligible intervals respectively.

**The radio’s wake schedule is still unknown.** We measured timestamps exposed by the API. We could have missed intermediate reports. In the later HomeKit test, the controller recorded a start 19 seconds before the next predicted idle report. Waiting for a five-minute reporting boundary would have been a poor way to predict when the heater would turn on.

### Does the iPhone app have to stay open?

In one supervised trial the owner tapped Start in the official Nootka app, force-quit it and then heard the heater click on. The controller recorded a 45-second session. The owner used Apple Home to stop it.

That single start went through with the app closed before the click. We couldn’t measure when the app submitted the request or the exact time it closed. Quitting before submission could give a different result. Closing the app is not a way to cancel a start.
