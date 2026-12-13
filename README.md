# OmaPill v2.0

A Dynamic-Island-style pill for the [Omarchy](https://omarchy.org/) bar. The compact pill anchors date, time, and weather in the center while prioritized live activities — AI agent fleet pulses & approvals, voice dictation waveform, OBS LIVE/REC, 3D printer progress, downloads, meetings, music, and OSD — claim the sides. Hover, click, scroll, middle-click, or right-click to interact without friction.

![Compact island](docs/screenshots/compact.png)

| Calendar card | Quick add |
| --- | --- |
| ![Calendar card](docs/screenshots/calendar-card.png) | ![Quick add](docs/screenshots/quick-add.png) |

Screenshots are rendered offscreen from `tools/preview` with a fictional calendar.

## Features

- **Compact island & micro-gestures**: zero-aim top-edge hit target (`y = 0`), wheel volume / `Shift+wheel` brightness, middle-click Play/Pause (or Mic Mute in Streaming/Meeting mode), right-click quick Mode switcher, minute-aligned idle clock, and lazy-loaded expanded shelf for near-zero idle battery impact.
- **Modes (`coding` · `streaming` · `meeting` · `focus`)**: switch from the shelf header, right-click menu, or CLI (`omapill mode <name>`), with optional automatic DND syncing (`omarchy-dnd` / `makoctl`) and auto-switching for OBS/meetings.
- **Generic Live-Activity push bus & AI Agent Fleet**: push any live status/progress pill via `omapill activity set|clear`, track Claude / Codex / AGY / Juno / Izzy via `omapill agent status` and `omapill fleet inbox`, and answer agent approvals with `Y`/`N`/`D`/`J`/`Esc`.
- **Shelf of cards** (free-placement grid with S/M/L/W sizes, keyboard shortcuts `1-9`, `/`, `E`, `Esc`, and a ⚙ Settings popover):
  - **Now Playing**: unified MPRIS + optional Plexamp (`♡`, stations, playlists) with a 2-column Wide deck and inline PipeWire output picker.
  - **Calendar**: Google Calendar month grid, day view, reminders and quick add (`Alt+Shift+Space`). Ported from [OmaCal](https://github.com/crmne/omacal).
  - **File Tray**: drag files in and out, out-of-process file picker (`zenity`/`kdialog`), auto-captured screenshots & screen recordings (`screenshot-*.png`, `recording-*.mp4|mkv|webm`), downloads, and Taildrop.
  - **Clipboard**: disk-backed history, search (`/`), 2-column Wide preview pane, and keyring-encrypted pins.
  - **Focus**: focus/break timer with optional chime.
  - **Agents**: unified AI fleet status, unread fleet-mail banner, 1-click window jump, and Omarchy usage collectors (Claude, Codex, Antigravity).
  - **Homelab & Studio** *(opt-in)*: OBS Studio LIVE/REC + scene/mic controls, up to 5 Home Assistant 3D printers, 1-tap studio lights/scenes, and Unraid health.
  - **Teleprompter**: scrolling script with keyboard controls (`Space`, `Up`/`Down`, `R`, `Esc`).
  - **Controls**: live-throttled volume & brightness sliders, battery/AirPods glance, and quick screenshot.
- **Smart DropZones**: drag one or many files onto the top edge to Tray, Copy, multi-file Taildrop (with pinned peers), OCR images to clipboard (`tesseract`), Strip EXIF & Compress, Zip & Copy, or open `.stl`/`.3mf`/`.obj` models in your 3D slicer.
- **Event-driven backend**: Linux `inotify` + Hyprland `.socket2.sock` events, slice-hashed delta publishing (zero JSON frames on unchanged ticks), Unix socket allowlist with redacted `status`, and opt-in adapters that sleep on `asyncio.Event` when disabled.

## Requirements

Omarchy 4 (Quickshell shell) and Python 3.9+, plus:

```sh
omarchy pkg add python-cryptography libsecret wl-clipboard brightnessctl ttf-material-symbols-variable
```

`ttf-material-symbols-variable` provides the icon font. Without it the icons do not render (they are hidden rather than shown as text), and `python3 -B $OMAPILL/bin/omapill doctor` reports the missing font.

Optional: `tailscale` (Taildrop), Claude Code / Codex (approvals and usage), an AirPods status file (see below).

## Install

```sh
omarchy plugin add https://github.com/joemc1470/omapill.git --enable
```

Then put it in the middle of the bar (Omarchy bar settings, or edit `bar.centerAnchor` in `~/.config/omarchy/shell.json`), and run `omarchy-restart-shell` if the bar keeps old QML cached.

Or from a clone, with a rollback copy and an `omapill` launcher in `~/.local/bin`:

```sh
python3 -B scripts/install.py --enable --center
```

`--center` makes OmaPill the bar's center anchor; without it, your bar layout is left alone.

The commands below use:

```sh
OMAPILL=~/.config/omarchy/plugins/io.github.joemc1470.omapill
```

## Use & CLI

Hover to peek, click to pin open, right-click for Modes, scroll for volume (`Shift+scroll` for brightness), or summon via Omarchy:

```sh
omarchy-shell shell summon io.github.joemc1470.omapill '{}'
omarchy-shell shell summon io.github.joemc1470.omapill '{"tab":"Files"}'          # reveal a card
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"teleprompter"}'
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"tray"}'          # choose widgets
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"quickadd"}'      # new calendar event
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"modes"}'         # mode switcher
```

v2 companion CLI commands (over the allowlisted Unix socket):

```sh
omapill activity set build.1 "Building" --progress 0.6 --tint cyan --ttl 60
omapill activity clear build.1
omapill agent status claude working --task "Refactoring bridge" --quota 42
omapill fleet inbox --unread 2 --sender izzy --subject "Wave 2 ready"
omapill mode streaming
omapill doctor
```

Multi-host Tailscale deployment & version-skew check:

```sh
python3 scripts/deploy.py --dry-run --validate --hosts local,x13,p14
```

## Configuration

Settings live in `~/.config/omapill/settings.json`. Use the shelf's ⚙ Settings popover (or edit `settings.json` directly — changes reload via `inotify`). Privileged operations like `settings.set` are restricted to the trusted UI channel, not the Unix socket.

| Key | Default | Meaning |
| --- | --- | --- |
| `shelfCards` | `["nowplaying","focus"]` | Cards on the shelf, in order (`homelab` available when OBS/Homelab enabled) |
| `welcome` | `false` | Opt-in login greeting animation |
| `autoModes` | `true` | Auto-switch Modes on OBS live / upcoming meetings |
| `pinnedPeers` | `["x13","p14","iphone","tower"]` | Pinned Taildrop quick targets in DropZones |
| `temperatureUnit` | from your locale | `celsius` or `fahrenheit` |
| `focusMinutes` / `breakMinutes` / `focusSound` | 25 / 5 / true | Focus timer |
| `alertLeadMinutes` | 15 | How early an event without a reminder appears in the island |
| `calendarNotifications` | true | Desktop notifications for Google reminders |
| `quickAddShortcut` | `ALT + SHIFT + SPACE` | Quick-add bind; empty string turns it off |
| `teleprompterWpm` | 140 | Teleprompter speed |
| `blipMessages` / `plexamp` | `false` | Optional integrations |
| `obs` (`obsEnabled`) / `homelab` (`homelabEnabled`) / `dictation` (`dictationEnabled`) | `false` | Opt-in v2 adapters (sleep on `asyncio.Event` when off) |

**Weather** uses the location you set for Omarchy's weather (`omarchy-weather-location`) and [Open-Meteo](https://open-meteo.com/). With no location set, OmaPill shows no weather; it never guesses where you are.

## Google Calendar

1. In Google Cloud, create a project, enable the Calendar API, configure the OAuth consent screen (add yourself as a test user while it is in Testing), and create an OAuth client of type **Desktop app**. Download its JSON.
2. On the Calendar card, use the link button and pick that JSON, then finish the browser sign-in (read-only scopes). Or: `python3 -B $OMAPILL/bin/omapill calendar-auth /path/to/client.json`.
3. Choose calendars with the checklist button.
4. For quick add, use **Grant write access** on the card (adds the `calendar.events` scope).

Credentials are stored in your desktop keyring. Keep the client JSON private. Testing-mode refresh tokens can expire after 7 days; reconnect if the card asks.

## Optional integrations

Everything here is off or inert until you set it up.

### Agent approvals (Claude Code, Codex)

Adds a Claude Code `PermissionRequest` hook that asks OmaPill first. It merges with your existing hooks and permission rules and backs up your settings:

```sh
python3 -B $OMAPILL/scripts/integrate.py claude            # add
python3 -B $OMAPILL/scripts/integrate.py claude --remove   # remove
```

Restart running Claude sessions afterwards. If OmaPill is not running, Claude shows its normal prompt. A timeout or Deny never grants permission, and each Allow answers exactly one request.

For Codex, start a session through OmaPill's own app-server client (other Codex sessions keep their native prompts):

```sh
python3 -B $OMAPILL/bin/omapill codex --cwd /path/to/project
```

### Browser download progress (Chromium)

Load `$OMAPILL/browser` as an unpacked extension (`chrome://extensions`, Developer mode), copy its ID, then:

```sh
python3 -B $OMAPILL/scripts/integrate.py browser EXTENSION_ID   # --browser google-chrome or BraveSoftware/Brave-Browser for those
```

Only file names, paths, byte counts and speed are passed locally; no URLs. Without the extension, partial downloads in `~/Downloads` still show progress.

### Plexamp (`plexamp: true`)

A Plexamp card with stations, playlists and a ♡ button. To call your Plex server it reads the sign-in token Plexamp already stores in `~/.config/Plexamp/Local Storage`. The token never leaves the bridge process and is only sent to the Plex server Plexamp is playing from. Off by default; Plexamp still shows up as a normal MPRIS player in Now Playing.

### Blip iMessage toasts (`blipMessages: true`)

If you use the [Blip](https://plugins.omarchy.org/plugin.html?id=nixfred.blip) plugin, new messages it already chose to notify you about briefly expand the island; a click opens the thread. To see them, OmaPill watches desktop notification calls on your session bus (read-only), which is why it is off by default.

### AirPods

If an AirPods helper (such as an omarchy-pods / librepods setup) writes `~/.local/state/librepods/status.json` (schema version 1), the Controls card and Bluetooth toast show earbud and case battery. OmaPill does not install or control it.

## Remove

```sh
python3 -B $OMAPILL/scripts/integrate.py claude --remove   # only if you added the hook
omarchy plugin disable io.github.joemc1470.omapill
omarchy plugin remove io.github.joemc1470.omapill
```

Then delete `~/.config/omapill` (settings) and `~/.local/state/omapill` (tray entries, encrypted pins, installer backups) if you don't want to keep them. Remove the browser extension and its `io.omapill.downloads.json` native-host file if you installed them. The Google credentials are in your keyring under `application=omapill`.

## Development

```sh
python3 -B -m unittest discover -s tests -q
omarchy plugin validate .
```

`tools/preview/` renders the calendar card, quick add and compact island offscreen with fictional data (see the header of `tools/preview/shell.qml`). See [docs/verification.md](docs/verification.md) for what is and is not covered by tests.

## Credits

- Look and behaviour inspired by the macOS notch apps **Droppy** and **NotchView**. No code from either.
- Calendar model and quick add ported from [OmaCal](https://github.com/crmne/omacal) by Carmine Paolino (MIT). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Icons: [Material Symbols](https://fonts.google.com/icons) (Apache 2.0, installed separately).

## License

MIT. See [LICENSE](LICENSE).
