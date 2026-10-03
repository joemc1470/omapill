# Verification scope

Developed and tested on Omarchy 4.0.4 (Quickshell 0.3.1, Qt 6.11, Hyprland 0.56) with Python 3.14. The unit and IPC tests also run on macOS.

```sh
python3 -B -m unittest discover -s tests -q
omarchy plugin validate .
```

Automated checks cover approval request expiry, one-shot resolution, session isolation, disconnect invalidation, Claude hook subprocess transport, Codex response correlation, file validation, encrypted pin persistence, sensitive clipboard exclusion, calendar event filtering and the OmaCal-derived calendar rules (time zones, all-day events, reminders, quick-add parsing), idempotent Claude configuration merging, Plex server trust and token handling, and that the optional integrations stay off until enabled.

Live checks done on the author's machine: plugin validation, service startup, MPRIS title and art, volume/brightness/battery telemetry, agent usage data, and a synthetic permission request answered from the island (the proposed command is never executed).

Not covered by automated tests, and worth checking yourself: Google OAuth and real meetings, the browser extension's download progress, AirPods status, real Claude/Codex permission requests, cross-application drag-out, and Taildrop delivery.
