import QtQuick
import QtQuick.Controls as C
import qs.Commons
import qs.Commons as Commons

// Compact settings popover opened from Shelf.qml's header ⚙ button.
// Houses all general & opt-in integration toggles previously crowded into CardControls.
Rectangle {
    id: root
    property var shelf: null
    readonly property var settings: shelf?.snapshot?.settings || ({})
    signal closeRequested()

    width: 286
    height: Math.min(340, col.implicitHeight + 52)
    radius: 18
    color: "#0e0e10"
    border.width: 1
    border.color: "#2c2c2e"

    // Absorb clicks inside the popover so they don't pass through to cards underneath.
    MouseArea { anchors.fill: parent }

    Item {
        id: head
        x: 14; y: 10
        width: parent.width - 28; height: 24
        Row {
            anchors.verticalCenter: parent.verticalCenter; spacing: 6
            Glyph { text: "settings"; size: 15; color: Commons.Color.accent; anchors.verticalCenter: parent.verticalCenter }
            IslandText { text: "OmaPill Settings"; font.pixelSize: 12; font.weight: Font.DemiBold; anchors.verticalCenter: parent.verticalCenter }
        }
        IconButton {
            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            icon: "close"; size: 22; iconSize: 14; tint: Commons.Color.muted
            Accessible.name: "Close settings"
            onClicked: root.closeRequested()
        }
    }

    Flickable {
        id: flick
        x: 14; y: 40
        width: parent.width - 28
        height: parent.height - 50
        contentHeight: col.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }

        Column {
            id: col
            width: flick.width - 6
            spacing: 4

            IslandText { text: "GENERAL"; font.pixelSize: 9; font.weight: Font.DemiBold; secondary: true }
            ToggleRow { width: parent.width; text: "Expand on hover"; checked: root.settings.hover !== false; onToggled: v => root.shelf.setting("hover", v) }
            ToggleRow { width: parent.width; text: "Welcome on login"; checked: root.settings.welcome === true; onToggled: v => root.shelf.setting("welcome", v) }
            ToggleRow { width: parent.width; text: "Auto-switch modes"; checked: root.settings.autoModes !== false; onToggled: v => root.shelf.setting("autoModes", v) }
            ToggleRow { width: parent.width; text: "Focus chime sound"; checked: root.settings.focusSound !== false; onToggled: v => root.shelf.setting("focusSound", v) }

            Rectangle { width: parent.width; height: 1; color: "#1e1e21" }
            IslandText { text: "INTEGRATIONS"; font.pixelSize: 9; font.weight: Font.DemiBold; secondary: true }
            ToggleRow { width: parent.width; text: "Plexamp extras (♡ & stations)"; checked: root.settings.plexamp === true; onToggled: v => root.shelf.setting("plexamp", v) }
            ToggleRow { width: parent.width; text: "Blip iMessage toasts"; checked: root.settings.blipMessages === true; onToggled: v => root.shelf.setting("blipMessages", v) }
            ToggleRow { width: parent.width; text: "Calendar notifications"; checked: root.settings.calendarNotifications !== false; onToggled: v => root.shelf.setting("calendarNotifications", v) }
            ToggleRow { width: parent.width; text: "OBS Studio controls"; checked: root.settings.obs === true; onToggled: v => root.shelf.setting("obs", v) }
            Column {
                visible: root.settings.obs === true
                width: parent.width
                spacing: 4
                IslandField {
                    id: obsUrlField
                    width: parent.width
                    label: "OBS WEBSOCKET URL"
                    placeholderText: "ws://127.0.0.1:4455"
                    text: root.settings.obsUrl || "ws://127.0.0.1:4455"
                    onEditingFinished: if (text.trim() !== (root.settings.obsUrl || "")) root.shelf.setting("obsUrl", text.trim())
                    onSubmit: editingFinished()
                }
                IslandField {
                    id: obsPassField
                    width: parent.width
                    label: "OBS PASSWORD (WRITE-ONLY)"
                    echoMode: TextInput.Password
                    placeholderText: "Leave blank if none"
                    onEditingFinished: if (text.length > 0) { root.shelf.setting("obsPassword", text); text = ""; }
                    onSubmit: editingFinished()
                }
            }
            ToggleRow { width: parent.width; text: "Homelab & 3D Printers"; checked: root.settings.homelab === true; onToggled: v => root.shelf.setting("homelab", v) }
            Column {
                visible: root.settings.homelab === true
                width: parent.width
                spacing: 4
                IslandField {
                    id: haUrlField
                    width: parent.width
                    label: "HOME ASSISTANT URL"
                    placeholderText: "https://ha.local:8123"
                    text: root.settings.haUrl || ""
                    onEditingFinished: if (text.trim() !== (root.settings.haUrl || "")) root.shelf.setting("haUrl", text.trim())
                    onSubmit: editingFinished()
                }
                IslandField {
                    id: haTokField
                    width: parent.width
                    label: "HA LONG-LIVED TOKEN (WRITE-ONLY)"
                    echoMode: TextInput.Password
                    placeholderText: "Paste token and press Enter"
                    onEditingFinished: if (text.length > 0) { root.shelf.setting("haToken", text); text = ""; }
                    onSubmit: editingFinished()
                }
            }
            ToggleRow { width: parent.width; text: "Live voice dictation"; checked: root.settings.dictation === true; onToggled: v => root.shelf.setting("dictation", v) }
        }
    }
}
