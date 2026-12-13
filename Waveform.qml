import QtQuick
import qs.Commons

// Equalizer / live audio waveform. Uses real `levels` (0..1 per bar, e.g. dictation RMS)
// when supplied; otherwise runs a lightweight decorative pulse ONLY while playing & visible.
Row {
    id: root
    property bool playing: false
    property var levels: []
    property int bars: 5
    property real barWidth: 3
    property int maxHeight: 16
    property color color: "#c89bff"
    readonly property bool hasLiveLevels: Array.isArray(levels) && levels.length > 0
    spacing: 2
    height: maxHeight
    Repeater {
        model: root.bars
        Rectangle {
            id: bar
            required property int index
            property real syntheticLevel: 0.25
            readonly property real liveLevel: root.hasLiveLevels
                ? Math.max(0.15, Math.min(1.0, Number(root.levels[index % root.levels.length]) || 0.15))
                : (root.playing ? syntheticLevel : 0.18)
            anchors.verticalCenter: parent.verticalCenter
            width: root.barWidth
            radius: width / 2
            color: root.color
            height: Math.max(root.barWidth, root.maxHeight * liveLevel)
            Behavior on height { NumberAnimation { duration: Style.duration(root.hasLiveLevels ? 90 : 170); easing.type: Easing.OutCubic } }
            Timer {
                interval: 150 + bar.index * 37
                running: !root.hasLiveLevels && root.playing && root.visible && Style.duration(1) > 0
                repeat: true
                onTriggered: bar.syntheticLevel = 0.25 + Math.random() * 0.75
            }
        }
    }
}
