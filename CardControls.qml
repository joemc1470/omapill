import QtQuick
import QtQuick.Controls as C

// Controls: volume, brightness, battery, AirPods, screenshot, activity, settings.
Card {
    id: card
    title: card.small ? "" : "Controls"
    icon: "tune"
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property var sys: snapshot.system || ({})
    function percent(v) { return v === null || v === undefined ? "—" : Math.round(v) + "%"; }
    extras: [
        IconButton { icon: "screenshot_region"; size: 26; iconSize: 16; visible: !card.small; Accessible.name: "Screenshot"; onClicked: { card.shelf.closeRequested(); card.shelf.act("screenshot", {mode: "region"}); } }
    ]
    // Small: just the two sliders, stacked, no labels or extra sections.
    Column {
        anchors.fill: parent
        anchors.topMargin: 4
        visible: card.small
        spacing: 10
        Row {
            width: parent.width; spacing: 4
            IconButton { icon: card.sys.volume?.muted ? "volume_off" : "volume_up"; size: 22; iconSize: 14; enabled: !!card.sys.volume; Accessible.name: card.sys.volume?.muted ? "Unmute" : "Mute"; onClicked: card.shelf.act("audio.mute") }
            IslandSlider { width: parent.width - 22 - 4; from: 0; to: 100; value: card.sys.volume?.percent || 0; enabled: !!card.sys.volume
                           onMoved: if (!pressed) card.shelf.act("audio.set", {value: Math.round(value)})
                           onPressedChanged: if (!pressed) card.shelf.act("audio.set", {value: Math.round(value)}) }
        }
        Row {
            width: parent.width; spacing: 4
            Glyph { width: 22; height: 22; text: "light_mode"; size: 14; color: "#d1d1d6" }
            IslandSlider { width: parent.width - 22 - 4; from: 1; to: 100; value: card.sys.brightness || 1; enabled: card.sys.brightness !== null && card.sys.brightness !== undefined
                           onMoved: if (!pressed) card.shelf.act("brightness.set", {value: Math.round(value)})
                           onPressedChanged: if (!pressed) card.shelf.act("brightness.set", {value: Math.round(value)}) }
        }
    }
    Flickable {
        visible: !card.small
        id: flick
        anchors.fill: parent
        contentHeight: col.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
        Column {
            id: col
            width: flick.width - 6
            spacing: 4
            Row {
                width: parent.width; spacing: 4
                IconButton { icon: card.sys.volume?.muted ? "volume_off" : "volume_up"; size: 26; iconSize: 16; enabled: !!card.sys.volume; Accessible.name: card.sys.volume?.muted ? "Unmute" : "Mute"; onClicked: card.shelf.act("audio.mute") }
                IslandSlider { width: parent.width - 26 - 40 - 8; from: 0; to: 100; value: card.sys.volume?.percent || 0; enabled: !!card.sys.volume
                               onMoved: if (!pressed) card.shelf.act("audio.set", {value: Math.round(value)})
                               onPressedChanged: if (!pressed) card.shelf.act("audio.set", {value: Math.round(value)}) }
                IslandText { width: 40; height: 26; text: card.percent(card.sys.volume?.percent); font.pixelSize: 10; horizontalAlignment: Text.AlignRight; font.features: ({"tnum": 1}) }
            }
            Row {
                width: parent.width; spacing: 4
                Glyph { width: 26; height: 26; text: "light_mode"; size: 16; color: "#d1d1d6" }
                IslandSlider { width: parent.width - 26 - 40 - 8; from: 1; to: 100; value: card.sys.brightness || 1; enabled: card.sys.brightness !== null && card.sys.brightness !== undefined
                               onMoved: if (!pressed) card.shelf.act("brightness.set", {value: Math.round(value)})
                               onPressedChanged: if (!pressed) card.shelf.act("brightness.set", {value: Math.round(value)}) }
                IslandText { width: 40; height: 26; text: card.percent(card.sys.brightness); font.pixelSize: 10; horizontalAlignment: Text.AlignRight; font.features: ({"tnum": 1}) }
            }
            Row {
                spacing: 6; height: 22
                Glyph { text: card.sys.battery ? (/charg/i.test(card.sys.battery.status) && !/dis/i.test(card.sys.battery.status) ? "battery_charging_full" : "battery_5_bar") : "power"; size: 15; color: "#30d158"; anchors.verticalCenter: parent.verticalCenter }
                IslandText { anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 11
                             text: card.sys.battery ? card.percent(card.sys.battery.percent) + " · " + card.sys.battery.status + (card.sys.battery.minutes ? " · about " + Math.round(card.sys.battery.minutes / 60 * 10) / 10 + "h left" : "") : "No system battery" }
            }
            Row {
                visible: !!card.snapshot.pods; spacing: 6; height: 22
                Glyph { text: "earbuds"; size: 15; color: "#d1d1d6"; anchors.verticalCenter: parent.verticalCenter }
                IslandText { anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 11
                             text: (card.snapshot.pods?.name || "AirPods") + "  " + (card.snapshot.pods?.levels || []).map(l => l.name + " " + l.level + "%" + (l.charging ? "⚡" : "")).join(" · ") }
            }
            Item { width: 1; height: 4 }
            Row {
                spacing: 6
                PillButton { text: "Activity"; onClicked: card.shelf.act("activity.refresh") }
            }
            Repeater {
                model: card.snapshot.activity || []
                IslandText { required property var modelData; width: col.width; text: modelData.name + " · " + modelData.cpu + "% CPU"; font.pixelSize: 10 }
            }
            PillText { visible: (card.snapshot.activity || []).length > 0; width: parent.width; text: "CPU activity is not a measurement of app battery drain."; font.pixelSize: 10; color: "#8e8e93" }
            Item { width: 1; height: 4 }
            IslandText { text: "Settings"; font.pixelSize: 10; font.weight: Font.DemiBold; secondary: true }
            ToggleRow { width: parent.width; text: "Expand on hover"; checked: card.snapshot.settings?.hover !== false; onToggled: v => card.shelf.setting("hover", v) }
            ToggleRow { width: parent.width; text: "Welcome on login"; checked: card.snapshot.settings?.welcome !== false; onToggled: v => card.shelf.setting("welcome", v) }
            PillText { width: parent.width; font.pixelSize: 10; color: "#8e8e93"
                       text: "Taildrop uses your signed-in Tailscale devices. AirPods status appears when your AirPods plugin is running. Google needs a Desktop OAuth client JSON (Meetings → link)." }
            PillText { width: parent.width; font.pixelSize: 10; color: "#8e8e93"
                       text: "Agent setup: run scripts/integrate.py claude in the plugin folder. Start managed Codex sessions with bin/omapill codex --cwd PROJECT. Browser download progress needs the included Downloads extension." }
        }
    }
}
