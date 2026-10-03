# OmaPill

A Dynamic-Island-style pill for the [Omarchy](https://omarchy.org/) bar. The compact pill shows the date, time and weather, plus whatever is happening right now: music, volume, a meeting about to start, a focus timer. Hover or click it and it morphs into a shelf of widget cards.

![Compact island](docs/screenshots/compact.png)

| Calendar card | Quick add |
| --- | --- |
| ![Calendar card](docs/screenshots/calendar-card.png) | ![Quick add](docs/screenshots/quick-add.png) |

Screenshots are rendered offscreen from `tools/preview` with a fictional calendar.

## Features

- **Compact island**: date · time · weather in the middle; live activities on the sides (album art or a pending approval on the left; volume/brightness/mic OSD, the next calendar event, the focus timer or an audio waveform on the right).
- **Shelf of cards** (up to three per row; choose and reorder them with the ▦ button):
  - **Now Playing**: any MPRIS player, with art, seek, shuffle/repeat, player switch and PipeWire output picker.
  - **Calendar**: Google Calendar month grid, day view, reminders and quick add (Alt+Shift+Space). Ported from [OmaCal](https://github.com/crmne/omacal).
  - **File Tray**: drag files in and out, open, copy, pin; new screenshots land here; Taildrop send if you use Tailscale. Removing an entry never deletes the file.
  - **Clipboard**: text and image history, search, encrypted pins (needs an unlocked Secret Service keyring; no plaintext fallback).
  - **Focus**: a focus/break timer with an optional chime.
  - **Agents**: Claude Code and Codex usage from Omarchy's usage collectors, and a list of running agent terminals to jump to.
  - **Teleprompter**: scrolling text at a set words-per-minute.
  - **Controls**: volume, brightness, battery, AirPods (optional), CPU activity and a screenshot button.
- **Drop zones**: drag a file onto the island to send it to the Tray, copy it, or Taildrop it.
- **Agent approvals** (optional, see below): answer Claude Code and Codex permission prompts from the island.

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

## Use

Hover to peek, click to pin open, Escape or a click outside closes it. You can also summon it:

```sh
omarchy-shell shell summon io.github.joemc1470.omapill '{}'
omarchy-shell shell summon io.github.joemc1470.omapill '{"tab":"Files"}'          # reveal a card
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"teleprompter"}'
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"tray"}'          # choose widgets
omarchy-shell shell summon io.github.joemc1470.omapill '{"mode":"quickadd"}'      # new calendar event
```

## Configuration

Settings live in `~/.config/omapill/settings.json`. The shelf and its cards write most of them for you. To change one from a terminal while the shell is running:

```sh
python3 -B $OMAPILL/bin/omapill rpc settings.set '{"key":"temperatureUnit","value":"celsius"}'
```

| Key | Default | Meaning |
| --- | --- | --- |
| `shelfCards` | `["nowplaying","focus"]` | Cards on the shelf, in order |
| `temperatureUnit` | from your locale | `celsius` or `fahrenheit` |
| `focusMinutes` / `breakMinutes` / `focusSound` | 25 / 5 / true | Focus timer |
| `alertLeadMinutes` | 15 | How early an event without a reminder appears in the island |
| `calendarNotifications` | true | Desktop notifications for Google reminders |
| `quickAddShortcut` | `ALT + SHIFT + SPACE` | Quick-add bind; empty string turns it off |
| `teleprompterWpm` | 140 | Teleprompter speed |
| `blipMessages` | false | Optional integration, see below |
| `plexamp` | false | Optional integration, see below |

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
