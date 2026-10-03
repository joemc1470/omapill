import QtQuick
import QtQuick.Controls as C
import qs.Commons

// Quick add (Alt+Shift+Space, or + on the Calendar card): OmaCal's new-event form as an
// island mode. Days and times are typed loosely ("fri", "next mon", "3 oct"; "9", "930",
// "9:30pm", "21.30"; an end before the start is the next morning). The bridge parses
// (calmodel.validate_event) so the preview and the created event always agree.
// Keys: Tab/Shift+Tab fields · Up/Down in a time ±15 min, in the day ±1 day ·
// Alt+←/→ calendar · Alt+↑/↓ reminder · Alt+A all day · Enter add · Esc cancel.
Item {
    id: root
    property var service: null
    property bool active: false
    readonly property int preferredWidth: 560
    readonly property int preferredHeight: 238
    readonly property var snapshot: service ? service.snapshot : ({})
    readonly property bool canWrite: !!snapshot.calendarCanWrite
    readonly property var calendars: ((snapshot.calendarView || {}).calendars || []).filter(c => c.writable)
    readonly property var reminders: [["", "Default reminder"], ["10m", "10 min before"], ["30m", "30 min before"], ["1h", "1 hour before"], ["1d", "1 day before"]]
    readonly property color accent: Color.accent
    property int calendarIndex: 0
    property int reminderIndex: 0
    property bool allDay: false
    property string preview: ""
    property string problem: ""
    property bool busy: false
    signal closeRequested()

    function form() {
        const cal = calendars[calendarIndex];
        return {title: titleField.text, day: dayField.text, start: startField.text, end: endField.text, allDay: allDay,
                endDay: allDay ? endField.text : "", location: placeField.text, calendarId: cal ? cal.id : "primary",
                remind: reminders[reminderIndex][0]};
    }
    function open(day) {
        titleField.text = ""; placeField.text = ""; endField.text = "";
        dayField.text = day && snapshot.calendarView && day !== snapshot.calendarView.today ? day : "today";
        startField.text = suggestedStart(day);
        allDay = false; reminderIndex = 0; problem = ""; busy = false;
        const last = snapshot.settings?.lastCalendarId;
        calendarIndex = Math.max(0, calendars.findIndex(c => c.id === last));
        refreshPreview();
        Qt.callLater(() => titleField.forceActiveFocus());
    }
    function suggestedStart(day) {
        const now = new Date();
        const today = snapshot.calendarView ? snapshot.calendarView.today : "";
        if (day && day !== today) return "9:00am";
        let m = Math.ceil((now.getHours() * 60 + now.getMinutes() + 1) / 30) * 30;
        if (m >= 1440) m = 1410;
        const h = Math.floor(m / 60), mm = String(m % 60).padStart(2, "0");
        return (h % 12 || 12) + ":" + mm + (h < 12 ? "am" : "pm");
    }
    // Up/Down in a time: move to the next/previous 15-minute mark (OmaCal's nudgeClock).
    function nudge(field, delta) {
        const t = /^(\d{1,2})(?:[:.h]?(\d{2}))?\s*(a|am|p|pm)?$/i.exec(field.text.trim());
        let minutes = 9 * 60;
        if (t) {
            let h = parseInt(t[1]); const mm = parseInt(t[2] || "0"); const s = (t[3] || "").toLowerCase();
            if (s.startsWith("p") && h !== 12) h += 12;
            if (s.startsWith("a") && h === 12) h = 0;
            minutes = h * 60 + mm;
        }
        const snapped = delta > 0 ? Math.floor(minutes / 15) * 15 + 15 : Math.ceil(minutes / 15) * 15 - 15;
        const w = ((snapped % 1440) + 1440) % 1440, h = Math.floor(w / 60);
        field.text = (h % 12 || 12) + ":" + String(w % 60).padStart(2, "0") + (h < 12 ? "am" : "pm");
    }
    function nudgeDay(delta) {
        const today = snapshot.calendarView ? snapshot.calendarView.today : "";
        const base = /^\d{4}-\d{2}-\d{2}$/.test(dayField.text) ? dayField.text : (dayField.text === "tomorrow" ? "" : today);
        if (!base && dayField.text !== "tomorrow") return;
        const d = new Date((base || today) + "T12:00:00");
        d.setDate(d.getDate() + delta + (dayField.text === "tomorrow" ? 1 : 0));
        dayField.text = Qt.formatDate(d, "yyyy-MM-dd");
    }
    function refreshPreview() { previewTimer.restart(); }
    function submit() {
        if (busy) return;
        if (!canWrite) { service.command("calendar.grantWrite"); return; }
        busy = true; problem = "";
        const f = form();
        service.command("calendar.create", {form: f});
        if (f.calendarId !== "primary") service.setting("lastCalendarId", f.calendarId);
    }
    function cycleCalendar(d) { if (calendars.length) calendarIndex = (calendarIndex + d + calendars.length) % calendars.length; refreshPreview(); }
    function cycleReminder(d) { reminderIndex = (reminderIndex + d + reminders.length) % reminders.length; }

    onActiveChanged: if (active) forceActiveFocus()
    Timer { id: previewTimer; interval: 160; onTriggered: if (root.service && root.active) root.service.command("calendar.preview", {form: root.form()}) }
    Connections {
        target: root.service
        function onActionResult(action, result) {
            if (action === "calendar.preview" && result) { root.preview = result.ok ? result.text : ""; root.problem = result.ok ? "" : result.error; }
            if (action === "calendar.create") { root.busy = false; root.closeRequested(); }
        }
        function onActionFailed(action, error) {
            if (action === "calendar.create") { root.busy = false; root.problem = error; }
        }
    }

    Keys.onPressed: event => {
        if (!(event.modifiers & Qt.AltModifier)) return;
        if (event.key === Qt.Key_Left) { cycleCalendar(-1); event.accepted = true; }
        else if (event.key === Qt.Key_Right) { cycleCalendar(1); event.accepted = true; }
        else if (event.key === Qt.Key_Up) { cycleReminder(-1); event.accepted = true; }
        else if (event.key === Qt.Key_Down) { cycleReminder(1); event.accepted = true; }
        else if (event.key === Qt.Key_A) { allDay = !allDay; refreshPreview(); event.accepted = true; }
    }
    Keys.onReturnPressed: submit()
    Keys.onEnterPressed: submit()
    Keys.onEscapePressed: closeRequested()

    // Header
    Row {
        x: 26; y: 8; height: 26; spacing: 7
        Glyph { text: "edit_calendar"; size: 16; color: root.accent; anchors.verticalCenter: parent.verticalCenter }
        IslandText { text: "New event"; font.pixelSize: 12; font.weight: Font.DemiBold; anchors.verticalCenter: parent.verticalCenter }
    }
    IconButton { x: parent.width - 26 - width; y: 8; icon: "close"; size: 26; iconSize: 16; tint: "#8e8e93"; Accessible.name: "Cancel"; onClicked: root.closeRequested() }

    Column {
        x: 26; y: 40
        width: parent.width - 52
        spacing: 6
        IslandField {
            id: titleField
            ring: root.accent; onSubmit: root.submit(); onCancel: root.closeRequested(); onEdited: root.refreshPreview()
            width: parent.width; label: "TITLE"; placeholderText: "What is it?"
            font.pixelSize: 14; font.weight: Font.DemiBold
            KeyNavigation.tab: dayField
        }
        Row {
            width: parent.width; spacing: 6
            IslandField {
                ring: root.accent; onSubmit: root.submit(); onCancel: root.closeRequested(); onEdited: root.refreshPreview()
                id: dayField; width: 132; label: "DAY"; placeholderText: "fri, 3 oct"
                KeyNavigation.tab: startField
                Keys.onUpPressed: { root.nudgeDay(-1); root.refreshPreview(); }
                Keys.onDownPressed: { root.nudgeDay(1); root.refreshPreview(); }
            }
            IslandField {
                ring: root.accent; onSubmit: root.submit(); onCancel: root.closeRequested(); onEdited: root.refreshPreview()
                id: startField; width: 96; label: "START"; placeholderText: "9:30"; visible: !root.allDay
                KeyNavigation.tab: endField
                Keys.onUpPressed: { root.nudge(startField, -15); root.refreshPreview(); }
                Keys.onDownPressed: { root.nudge(startField, 15); root.refreshPreview(); }
            }
            IslandField {
                ring: root.accent; onSubmit: root.submit(); onCancel: root.closeRequested(); onEdited: root.refreshPreview()
                id: endField; width: root.allDay ? 132 : 96; label: root.allDay ? "UNTIL (DAY)" : "END"; placeholderText: root.allDay ? "optional" : "+1 hour"
                KeyNavigation.tab: placeField
                Keys.onUpPressed: { if (!root.allDay) { root.nudge(endField, -15); root.refreshPreview(); } }
                Keys.onDownPressed: { if (!root.allDay) { root.nudge(endField, 15); root.refreshPreview(); } }
            }
            IslandField { ring: root.accent; onSubmit: root.submit(); onCancel: root.closeRequested(); onEdited: root.refreshPreview()
                id: placeField; width: parent.width - x; label: "PLACE"; placeholderText: "optional"; KeyNavigation.tab: titleField }
        }
        Row {
            width: parent.width; spacing: 6; height: 28
            IconButton {
                label: root.allDay ? "All day" : "Timed"; icon: root.allDay ? "wb_sunny" : "schedule"; size: 28; iconSize: 15
                fill: "#18181a"; tint: root.allDay ? root.accent : "#d1d1d6"; Accessible.name: "All day (Alt+A)"
                onClicked: { root.allDay = !root.allDay; root.refreshPreview(); }
            }
            IconButton {
                readonly property var cal: root.calendars[root.calendarIndex]
                label: cal ? cal.name : "Primary calendar"; icon: "circle"; size: 28; iconSize: 11
                fill: "#18181a"; tint: cal && cal.color ? cal.color : "#8e8e93"; Accessible.name: "Calendar (Alt+Left/Right)"
                onClicked: root.cycleCalendar(1)
            }
            IconButton {
                label: root.reminders[root.reminderIndex][1]; icon: "notifications"; size: 28; iconSize: 14
                fill: "#18181a"; tint: "#d1d1d6"; Accessible.name: "Reminder (Alt+Up/Down)"
                onClicked: root.cycleReminder(1)
            }
        }
        Item {
            width: parent.width; height: 32
            IslandText {
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width - addButton.width - 10
                text: root.problem || (root.canWrite ? root.preview : "Adding events needs Google write access (calendar.events).")
                color: root.problem ? "#ff6961" : (root.canWrite ? "#d1d1d6" : "#ff9f0a")
                font.pixelSize: 11
            }
            PillButton {
                id: addButton
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                text: !root.canWrite ? "Grant write access" : (root.busy ? "Adding…" : "Add")
                primary: root.canWrite; enabled: !root.busy
                onClicked: root.submit()
            }
        }
        IslandText {
            width: parent.width
            text: "Tab next · ↑↓ time/day · Alt+←→ calendar · Alt+↑↓ reminder · Alt+A all day · Enter add · Esc cancel"
            font.pixelSize: 9; color: "#636366"
        }
    }
}
