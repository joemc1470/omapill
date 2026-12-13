import QtQuick
import qs.Commons
import qs.Commons as Commons

// Round, borderless icon button in the Droppy style.
Item {
    id: root
    property string icon: ""
    property string label: ""
    property int size: 30
    property int iconSize: Math.round(size * 0.62)
    property color tint: "#f5f5f7"
    property color fill: "transparent"
    property bool active: false
    property color activeTint: Commons.Color.accent
    property bool filled: true
    signal clicked()
    implicitWidth: label ? row.implicitWidth + 20 : size
    implicitHeight: size
    opacity: enabled ? 1 : 0.35
    activeFocusOnTab: enabled
    Accessible.role: Accessible.Button
    Accessible.name: label || icon
    Keys.onReturnPressed: clicked()
    Keys.onSpacePressed: clicked()
    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: mouse.pressed ? Qt.rgba(1, 1, 1, 0.22) : (mouse.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : root.fill)
        border.width: root.activeFocus ? 1 : 0
        border.color: Commons.Color.accent
        Behavior on color { ColorAnimation { duration: Style.duration(120) } }
    }
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 5
        Glyph { text: root.icon; size: root.iconSize; filled: root.filled; color: root.active ? root.activeTint : root.tint; visible: root.icon !== ""; anchors.verticalCenter: parent.verticalCenter }
        IslandText { text: root.label; visible: root.label !== ""; font.pixelSize: 11; font.weight: Font.Medium; color: root.active ? root.activeTint : root.tint; anchors.verticalCenter: parent.verticalCenter }
    }
    scale: mouse.pressed ? 0.92 : 1
    Behavior on scale { NumberAnimation { duration: Style.duration(110); easing.type: Easing.OutCubic } }
    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        enabled: root.enabled
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }
}
