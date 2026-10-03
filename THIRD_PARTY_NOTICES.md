# Third-party notices

## OmaCal

Portions of OmaPill's calendar are ported from **OmaCal**
(<https://github.com/crmne/omacal>, commit `af7dae2`), MIT licensed:

> Copyright (c) 2026 Carmine Paolino
> Portions copyright (c) Omarchy contributors
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

What was ported (rewritten in Python for the bridge, or adapted in QML):

- `omapill/calmodel.py` — from `Calendar.js`: event day keys (all-day dates never
  read as instants; midnight ends don't spill), per-colour day chips with `+N`,
  the bar rules (window from the earliest reminder or `alertLeadMinutes`, the four
  priority ranks, `in 12m` / `until 2:30pm` / `+N`), reminder dedupe and grace,
  notification body and calendar-page icon, the loose day/clock parser, form
  validation (end before start = next morning).
- `omapill/shortcut.py` — from `ShortcutModel.js` / `ShortcutManager.qml`
  (itself adapted from OmaTasks): shortcut parsing, the `hyprctl binds` conflict
  check, and the tagged runtime bind/unbind.
- `CardMeetings.qml`, `QuickAdd.qml` — the month grid + day view and new-event
  form designs from `Panel.qml`, `EventCard.qml`, `EventForm.qml`, redrawn in
  OmaPill's island style.

OmaCal reads HEY; OmaPill reads Google Calendar. Recurring events come from
Google's own `singleEvents=true` expansion; OmaCal's local repeat expansion was
not ported.
