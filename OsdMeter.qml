import QtQuick
import qs.Commons

// NotchView-style volume/brightness meter: icon · segmented tick meter · percent.
Item {
    id: root
    property string kind: "volume"      // volume | brightness | battery | mic
    property real value: 0
    property bool muted: false
    property string label: ""
    readonly property int preferredWidth: mic ? 300 : 360
    readonly property bool mic: kind === "mic"
    readonly property int preferredHeight: mic ? 46 : 70
    readonly property int cornerRadius: 26
    readonly property int ticks: 40
    property real shown: value
    Behavior on shown { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
    readonly property real level: muted ? 0 : Math.max(0, Math.min(100, shown)) / 100
    function mix(a, b, t) { return Qt.rgba(a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, 1); }
    readonly property color cool: "#f2f2f7"
    readonly property color warm: kind === "battery" ? "#30d158" : "#ff9f45"

    Glyph {
        id: icon
        x: 22; y: 9
        size: 18
        text: root.mic ? (root.muted ? "mic_off" : "mic") : root.kind === "brightness" ? "light_mode" : root.kind === "battery" ? "battery_charging_full"
              : root.muted || root.value === 0 ? "volume_off" : (root.value < 34 ? "volume_mute" : (root.value < 67 ? "volume_down" : "volume_up"))
        color: root.mic ? (root.muted ? "#ff453a" : "#30d158") : (root.muted ? "#8e8e93" : "#f5f5f7")
    }
    Rectangle {   // red wash when the mic is muted
        anchors.fill: parent; visible: root.mic; z: -1
        bottomLeftRadius: root.cornerRadius; bottomRightRadius: root.cornerRadius
        color: root.muted ? Qt.rgba(1, 0.27, 0.23, 0.14) : "transparent"
    }
    IslandText {
        anchors.left: icon.right; anchors.leftMargin: 8; anchors.verticalCenter: icon.verticalCenter
        visible: root.kind === "battery" || root.mic
        text: root.mic ? (root.muted ? "Microphone muted" : "Microphone on") : root.label
        font.pixelSize: root.mic ? 13 : 11; font.weight: root.mic ? Font.DemiBold : Font.Normal
        color: root.mic ? (root.muted ? "#ff6961" : "#f5f5f7") : "#8e8e93"
    }
    IslandText {
        anchors.right: parent.right; anchors.rightMargin: 22; anchors.verticalCenter: icon.verticalCenter
        visible: !root.mic
        text: root.muted ? "Muted" : Math.round(root.value) + "%"
        font.pixelSize: 12; font.weight: Font.DemiBold; font.features: ({"tnum": 1})
    }
    Row {
        id: meter
        visible: !root.mic
        x: 22; y: 40
        width: parent.width - 44
        spacing: (width - root.ticks * 4) / (root.ticks - 1)
        Repeater {
            model: root.ticks
            Rectangle {
                required property int index
                readonly property bool lit: (index + 0.5) / root.ticks <= root.level
                width: 4; height: 16; radius: 2
                color: lit ? root.mix(root.cool, root.warm, root.level > 0 ? Math.pow(index / Math.max(1, root.ticks * root.level), 1.6) : 0) : "#2c2c2e"
                Behavior on color { ColorAnimation { duration: Style.duration(90) } }
            }
        }
    }
}
