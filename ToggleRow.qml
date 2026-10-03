import QtQuick

Item {
    id: root
    property string text: ""
    property bool checked: false
    signal toggled(bool value)
    implicitHeight: 26
    IslandText { anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter; anchors.right: sw.left; text: root.text; font.pixelSize: 11 }
    Rectangle {
        id: sw
        anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
        width: 34; height: 20; radius: 10
        color: root.checked ? "#30d158" : "#3a3a3c"
        Behavior on color { ColorAnimation { duration: 150 } }
        Rectangle { width: 16; height: 16; radius: 8; y: 2; x: root.checked ? 16 : 2; color: "white"; Behavior on x { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } } }
        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.toggled(!root.checked) }
    }
}
