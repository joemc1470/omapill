import QtQuick
import QtQuick.Controls as C
import qs.Commons

C.Slider {
    id: root
    implicitHeight: 22
    background: Rectangle {
        x: root.leftPadding; y: root.topPadding + root.availableHeight / 2 - height / 2
        width: root.availableWidth; height: 5; radius: 2.5
        color: "#3a3a3c"
        Rectangle { width: root.visualPosition * parent.width; height: parent.height; radius: parent.radius; color: root.enabled ? "#f5f5f7" : "#636366" }
    }
    handle: Rectangle {
        x: root.leftPadding + root.visualPosition * (root.availableWidth - width)
        y: root.topPadding + root.availableHeight / 2 - height / 2
        width: root.pressed ? 16 : 13; height: width; radius: width / 2
        color: "#ffffff"
        visible: root.enabled
        Behavior on width { NumberAnimation { duration: Style.duration(100); easing.type: Easing.OutCubic } }
    }
}
