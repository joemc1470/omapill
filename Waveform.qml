import QtQuick

// Fake-animated equalizer. Animates only while `playing`; flat otherwise.
Row {
    id: root
    property bool playing: false
    property int bars: 5
    property real barWidth: 3
    property int maxHeight: 16
    property color color: "#c89bff"
    spacing: 2
    height: maxHeight
    Repeater {
        model: root.bars
        Rectangle {
            id: bar
            required property int index
            property real level: 0.25
            anchors.verticalCenter: parent.verticalCenter
            width: root.barWidth
            radius: width / 2
            color: root.color
            height: Math.max(root.barWidth, root.maxHeight * (root.playing ? level : 0.18))
            Behavior on height { NumberAnimation { duration: 170; easing.type: Easing.OutQuad } }
            Timer {
                interval: 150 + bar.index * 37
                running: root.playing && root.visible
                repeat: true
                onTriggered: bar.level = 0.25 + Math.random() * 0.75
            }
        }
    }
}
