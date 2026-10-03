import QtQuick
import QtQuick.Controls as C
import qs.Commons

// Calendar (Google): month grid with per-calendar count chips, hover to list a day,
// click a day for its day view, click an event to open its meeting link or the event.
// Month/day/bar logic ported from OmaCal (MIT, Carmine Paolino); the bridge computes the
// view (calmodel.month_view) so this file only draws it.
Card {
    id: card
    title: "Calendar"
    icon: "calendar_month"
    property var shelf: null
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property var view: snapshot.calendarView || null
    readonly property bool connected: snapshot.calendarStatus === "Updated" || !!snapshot.calendarUpdated
    readonly property bool canWrite: !!snapshot.calendarCanWrite
    readonly property color accent: Color.accent
    property bool picking: false
    property string selected: ""
    readonly property string selectedKey: selected || (view ? view.today : "")
    readonly property var dayRows: view && view.days ? (view.days[selectedKey] || []) : []
    property var hoverCell: null
    property point hoverAt: Qt.point(0, 0)

    function dayTitle(key) {
        if (!key) return "";
        const d = new Date(key + "T12:00:00");
        const label = Qt.formatDate(d, "ddd MMM d");
        if (view && key === view.today) return "Today · " + label;
        return label;
    }
    function ink(color) { return "#1b2632"; }
    function chipColor(c) { return c.overflow ? "#3a3a3c" : (c.color || "#8e8e93"); }

    extras: [
        IconButton { visible: card.connected && card.canWrite; icon: "add"; size: 26; iconSize: 17; Accessible.name: "New event"
                     onClicked: card.shelf.quickAddRequested(card.selectedKey) },
        IconButton { visible: card.connected && !card.canWrite; icon: "edit_calendar"; label: "Grant write access"; size: 26; iconSize: 15
                     tint: "#8e8e93"; Accessible.name: "Grant write access"; onClicked: card.shelf.act("calendar.grantWrite") },
        IconButton { icon: "link"; size: 26; iconSize: 16; Accessible.name: "Connect Google Calendar"; onClicked: card.shelf.act("calendar.connect", {}) },
        IconButton { icon: "checklist"; size: 26; iconSize: 16; Accessible.name: "Calendars"; active: card.picking; onClicked: { card.picking = !card.picking; if (card.picking) card.shelf.act("calendar.list"); else card.shelf.interacted(); } },
        IconButton { icon: "refresh"; size: 26; iconSize: 16; Accessible.name: "Refresh"; onClicked: card.shelf.act("calendar.refresh") }
    ]

    // ---- calendar picker (replaces the grid while open)
    Flickable {
        visible: card.picking
        anchors.fill: parent
        contentHeight: pickCol.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        Column {
            id: pickCol
            width: parent.width - 6
            spacing: 2
            IslandText { width: parent.width; text: card.snapshot.calendarStatus || "Not connected"; font.pixelSize: 10; secondary: true }
            Repeater {
                model: card.snapshot.calendarList || []
                ToggleRow {
                    required property var modelData
                    width: pickCol.width
                    text: modelData.name + (modelData.writable === false ? "  · read-only" : "")
                    readonly property var ids: card.snapshot.settings?.calendarIds || ["primary"]
                    checked: ids.includes(modelData.id) || (modelData.primary && ids.includes("primary"))
                    onToggled: value => {
                        let next = ids.slice().filter(x => x !== modelData.id && !(modelData.primary && x === "primary"));
                        if (value) next.push(modelData.id);
                        card.shelf.setting("calendarIds", next);
                    }
                }
            }
        }
    }

    Item {
        id: main
        visible: !card.picking
        anchors.fill: parent

        // Month header: title, status, ‹ Today ›
        Item {
            id: monthBar
            width: parent.width; height: 24
            IslandText {
                anchors.verticalCenter: parent.verticalCenter
                text: card.view ? card.view.title : "Calendar"
                font.pixelSize: 13; font.weight: Font.DemiBold
            }
            IslandText {
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: nav.left; anchors.rightMargin: 6
                width: Math.min(implicitWidth, parent.width - 230)
                visible: !card.connected
                text: card.snapshot.calendarStatus || "Not connected"
                font.pixelSize: 10; color: "#ff9f0a"
            }
            Row {
                id: nav
                anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                spacing: 0
                IconButton { icon: "chevron_left"; size: 22; iconSize: 16; tint: "#8e8e93"; Accessible.name: "Previous month"
                             onClicked: card.shelf.act("calendar.month", {delta: -1}) }
                IconButton { label: "Today"; size: 22; tint: card.view && card.view.month !== card.view.today.slice(0, 7) || card.selected ? card.accent : "#636366"
                             Accessible.name: "Today"; onClicked: { card.selected = ""; card.shelf.act("calendar.month", {month: "today"}); } }
                IconButton { icon: "chevron_right"; size: 22; iconSize: 16; tint: "#8e8e93"; Accessible.name: "Next month"
                             onClicked: card.shelf.act("calendar.month", {delta: 1}) }
            }
        }

        // Weekday initials (Sunday first)
        Row {
            id: weekdays
            y: monthBar.height + 2
            Repeater {
                model: ["S", "M", "T", "W", "T", "F", "S"]
                IslandText {
                    required property string modelData
                    width: main.width / 7; height: 14
                    horizontalAlignment: Text.AlignHCenter
                    text: modelData; font.pixelSize: 9; font.weight: Font.DemiBold; color: "#636366"
                }
            }
        }

        // 6 × 7 month grid
        Grid {
            id: grid
            y: weekdays.y + 16
            columns: 7
            Repeater {
                model: card.view ? card.view.cells : []
                Item {
                    id: cell
                    required property var modelData
                    readonly property bool isSelected: modelData.key === card.selectedKey
                    width: main.width / 7; height: 27
                    Rectangle {
                        anchors.fill: parent; anchors.margins: 1
                        radius: 7
                        color: cellMouse.containsMouse ? "#1c1c1f" : "transparent"
                        border.width: cell.isSelected ? 1 : 0
                        border.color: cell.modelData.today ? card.accent : "#636366"
                    }
                    Rectangle {   // today: theme-accent dot behind the number
                        visible: cell.modelData.today
                        width: 17; height: 15; radius: 7.5
                        anchors.horizontalCenter: parent.horizontalCenter; y: 2
                        color: card.accent
                    }
                    IslandText {
                        anchors.horizontalCenter: parent.horizontalCenter; y: 2
                        height: 15
                        text: cell.modelData.day
                        font.pixelSize: 10; font.weight: cell.modelData.today ? Font.Bold : Font.Medium; font.features: ({"tnum": 1})
                        color: cell.modelData.today ? "#000000" : (!cell.modelData.inMonth ? "#48484a" : (cell.modelData.past ? "#8e8e93" : "#f5f5f7"))
                    }
                    Row {   // one chip per calendar colour; past three, "+N"
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: 17
                        spacing: 2
                        Repeater {
                            model: cell.modelData.chips
                            Rectangle {
                                required property var modelData
                                width: Math.max(11, chipText.implicitWidth + 5); height: 9; radius: 3
                                color: card.chipColor(modelData)
                                opacity: cell.modelData.inMonth ? (cell.modelData.past ? 0.55 : 1) : 0.35
                                Text {
                                    id: chipText
                                    anchors.centerIn: parent
                                    text: (parent.modelData.overflow ? "+" : "") + parent.modelData.count
                                    font.family: "Noto Sans"; font.pixelSize: 7; font.weight: Font.Bold
                                    color: parent.modelData.overflow ? "#f5f5f7" : card.ink(parent.modelData.color)
                                    textFormat: Text.PlainText
                                }
                            }
                        }
                    }
                    MouseArea {
                        id: cellMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onContainsMouseChanged: {
                            if (containsMouse && cell.modelData.lines.length) {
                                card.hoverCell = cell.modelData;
                                card.hoverAt = cell.mapToItem(main, 0, cell.height);
                            } else if (card.hoverCell && card.hoverCell.key === cell.modelData.key) card.hoverCell = null;
                        }
                        onClicked: { card.selected = cell.modelData.key; card.hoverCell = null; card.shelf.interacted(); }
                        onDoubleClicked: if (card.canWrite) card.shelf.quickAddRequested(cell.modelData.key)
                    }
                    Accessible.role: Accessible.Button
                    Accessible.name: modelData.key + ", " + modelData.count + " events"
                }
            }
        }

        // Day view: all-day pills, then event blocks (the one under way ringed + NOW).
        Rectangle { id: rule; y: grid.y + grid.height + 3; width: parent.width; height: 1; color: "#1e1e21" }
        IslandText {
            id: dayHeader
            y: rule.y + 5
            text: card.dayTitle(card.selectedKey)
            font.pixelSize: 10; font.weight: Font.DemiBold
            color: card.view && card.selectedKey === card.view.today ? card.accent : "#8e8e93"
        }
        Flickable {
            id: dayFlick
            y: dayHeader.y + 16
            width: parent.width; height: parent.height - y
            contentHeight: dayCol.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
            Column {
                id: dayCol
                width: dayFlick.width - 6
                spacing: 4
                Flow {
                    width: parent.width
                    spacing: 4
                    visible: card.dayRows.some(r => r.allDay)
                    Repeater {
                        model: card.dayRows.filter(r => r.allDay)
                        Rectangle {
                            required property var modelData
                            width: Math.min(dayCol.width, pillText.implicitWidth + 14); height: 18; radius: 9
                            color: modelData.color || "#8e8e93"
                            IslandText { id: pillText; anchors.centerIn: parent; width: Math.min(implicitWidth, dayCol.width - 14)
                                         text: parent.modelData.title; font.pixelSize: 10; font.weight: Font.DemiBold; color: "#1b2632" }
                            MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; enabled: parent.modelData.canOpen
                                        onClicked: card.shelf.act("calendar.open", {key: parent.modelData.key}) }
                        }
                    }
                }
                Repeater {
                    model: card.dayRows.filter(r => !r.allDay)
                    Rectangle {
                        id: block
                        required property var modelData
                        width: dayCol.width; height: 36; radius: 9
                        color: blockMouse.containsMouse && modelData.canOpen ? "#1f1f22" : "#18181a"
                        opacity: modelData.past ? 0.5 : 1
                        border.width: modelData.now ? 1.5 : 0
                        border.color: card.accent
                        Rectangle { x: 5; y: 6; width: 3; height: parent.height - 12; radius: 1.5; color: block.modelData.color || "#8e8e93" }
                        Column {
                            x: 14; anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - x - (nowBadge.visible ? nowBadge.width + 12 : 8)
                            spacing: 1
                            IslandText { width: parent.width; text: block.modelData.title; font.pixelSize: 11; font.weight: Font.DemiBold }
                            IslandText {
                                width: parent.width; secondary: true; font.pixelSize: 9
                                text: [block.modelData.when, block.modelData.calendar, block.modelData.location].filter(s => !!s).join(" · ")
                            }
                        }
                        Rectangle {
                            id: nowBadge
                            visible: block.modelData.now
                            anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                            width: 32; height: 15; radius: 7.5; color: card.accent
                            IslandText { anchors.centerIn: parent; text: "NOW"; font.pixelSize: 8; font.weight: Font.Bold; color: "#000000" }
                        }
                        MouseArea {
                            id: blockMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            enabled: block.modelData.canOpen
                            cursorShape: Qt.PointingHandCursor
                            onClicked: card.shelf.act("calendar.open", {key: block.modelData.key})
                        }
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.title + ", " + modelData.when + (modelData.now ? ", now" : "")
                    }
                }
                IslandText {
                    visible: !card.dayRows.length
                    text: card.connected ? "Nothing on this day." : "Connect Google Calendar with the link button."
                    secondary: true; font.pixelSize: 10
                }
            }
        }

        // Hover: the day's events, like OmaCal's grid tooltip.
        Rectangle {
            visible: !!card.hoverCell
            z: 10
            readonly property int w: Math.min(main.width, Math.max(150, hoverCol.implicitWidth + 16))
            width: w; height: hoverCol.implicitHeight + 12; radius: 9
            x: Math.max(0, Math.min(main.width - w, card.hoverAt.x - 20)); y: card.hoverAt.y + 2
            color: "#0b0b0c"; border.width: 1; border.color: "#2c2c2e"
            Column {
                id: hoverCol
                x: 8; y: 6
                spacing: 2
                Repeater {
                    model: card.hoverCell ? card.hoverCell.lines : []
                    IslandText { required property string modelData; text: modelData; font.pixelSize: 10; width: Math.min(implicitWidth, main.width - 16) }
                }
            }
        }
    }
}
