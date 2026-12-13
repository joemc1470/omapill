import QtQuick
import qs.Commons as Commons

// Teleprompter mode: script reader right under the camera.
// Keys: Space play/pause · ↑/↓ speed ±10 wpm · R restart · Esc close.
Item {
    id: root
    property var service: null
    property bool active: false
    readonly property var settings: service ? service.settings : ({})
    readonly property string script: settings.teleprompterText || ""
    readonly property int wpm: settings.teleprompterWpm || 140
    readonly property int preferredWidth: 640
    readonly property int preferredHeight: 250
    property bool playing: false
    property real elapsed: 0
    property real offset: 0
    readonly property int words: Math.max(1, script.split(/\s+/).filter(w => w).length)
    readonly property real pxPerSecond: body.contentHeight > 0 ? body.contentHeight / words * wpm / 60 : 0
    readonly property real maxOffset: Math.max(0, body.contentHeight - 24)
    signal closeRequested()

    function restart() { offset = 0; elapsed = 0; }
    function adjustWpm(delta) {
        if (!service) return;
        service.setting("teleprompterWpm", Math.max(60, Math.min(400, wpm + delta)));
    }
    function clock(s) { s = Math.floor(s); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }
    function handleKey(event) {
        if (event.key === Qt.Key_Space) { playing = !playing; return true; }
        if (event.key === Qt.Key_Up) { adjustWpm(10); return true; }
        if (event.key === Qt.Key_Down) { adjustWpm(-10); return true; }
        if (event.key === Qt.Key_R) { restart(); return true; }
        if (event.key === Qt.Key_Escape) { closeRequested(); return true; }
        return false;
    }

    onActiveChanged: { if (active) { restart(); playing = true; forceActiveFocus(); } else playing = false; }
    Keys.onPressed: event => {
        if (handleKey(event)) event.accepted = true;
    }

    Timer {
        interval: 33; repeat: true
        running: root.active && root.playing
        property double last: 0
        onRunningChanged: last = Date.now()
        onTriggered: {
            const t = Date.now(), dt = (t - last) / 1000; last = t;
            root.elapsed += dt;
            root.offset = Math.min(root.maxOffset, root.offset + root.pxPerSecond * dt);
            if (root.offset >= root.maxOffset) root.playing = false;
        }
    }

    // Top bar: play/pause, restart, close | − wpm +, timer
    Row {
        x: 26; y: 6; height: 26; spacing: 4
        IconButton { icon: root.playing ? "pause" : "play_arrow"; size: 26; iconSize: 18; tint: "#30d158"; Accessible.name: "Play or pause (Space)"; onClicked: root.playing = !root.playing }
        IconButton { icon: "replay"; size: 26; iconSize: 16; tint: "#d1d1d6"; Accessible.name: "Restart (R)"; onClicked: root.restart() }
        IconButton { icon: "close"; size: 26; iconSize: 16; tint: "#d1d1d6"; Accessible.name: "Close (Esc)"; onClicked: root.closeRequested() }
    }
    Row {
        anchors.right: parent.right; anchors.rightMargin: 26; y: 6; height: 26; spacing: 2
        IconButton { icon: "remove"; size: 24; iconSize: 14; tint: "#d1d1d6"; Accessible.name: "Slower (Down)"; onClicked: root.adjustWpm(-10) }
        IslandText { height: 26; text: root.wpm + " wpm"; font.pixelSize: 11; secondary: true; font.features: ({"tnum": 1}) }
        IconButton { icon: "add"; size: 24; iconSize: 14; tint: "#d1d1d6"; Accessible.name: "Faster (Up)"; onClicked: root.adjustWpm(10) }
        IslandText { height: 26; leftPadding: 8; text: root.clock(root.elapsed); font.pixelSize: 12; font.weight: Font.DemiBold; color: "#30d158"; font.features: ({"tnum": 1}) }
    }

    Item {
        id: viewport
        x: 26; y: 44
        width: parent.width - 52; height: parent.height - 44 - 14
        clip: true
        Glyph { x: -16; y: 3; text: "play_arrow"; size: 12; color: "#30d158"; visible: root.playing }
        Text {
            id: body
            y: 6 - root.offset
            width: parent.width
            text: root.script || "Paste a script into the Teleprompter card first."
            color: "#ffffff"
            font.family: Commons.Style.font.family; font.pixelSize: 22; font.weight: Font.DemiBold
            lineHeight: 1.18
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
        }
        Rectangle {
            width: parent.width; height: 14
            gradient: Gradient { GradientStop { position: 0; color: "#ff000000" } GradientStop { position: 1; color: "#00000000" } }
        }
        Rectangle {
            anchors.bottom: parent.bottom; width: parent.width; height: parent.height * 0.6
            gradient: Gradient { GradientStop { position: 0; color: "#00000000" } GradientStop { position: 1; color: "#e6000000" } }
        }
        MouseArea {
            anchors.fill: parent
            onWheel: wheel => { root.offset = Math.max(0, Math.min(root.maxOffset, root.offset - wheel.angleDelta.y / 3)); }
            onClicked: root.playing = !root.playing
        }
    }
}
