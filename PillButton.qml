import QtQuick
import QtQuick.Controls
import qs.Commons as Commons

// Capsule text button (Droppy style).
Button {
    id: root
    property bool danger: false
    property bool primary: false
    font.family: Commons.Style.font.family
    font.pixelSize: 11
    font.weight: Font.Medium
    hoverEnabled: true
    padding: 6
    leftPadding: 11; rightPadding: 11
    implicitHeight: 26
    background: Rectangle {
        radius: height / 2
        color: root.primary ? (root.down ? "#248a3d" : "#30d158") : root.danger ? (root.down ? "#8e1f1a" : (root.hovered ? "#5c1a16" : "#3a1512"))
               : (root.down ? "#48484a" : (root.hovered ? "#3a3a3c" : "#2c2c2e"))
        border.width: root.activeFocus ? 1 : 0
        border.color: Commons.Color.accent
    }
    contentItem: Text {
        text: root.text
        font: root.font
        color: !root.enabled ? "#636366" : root.primary ? "#000000" : root.danger ? "#ff6961" : "#f5f5f7"
        textFormat: Text.PlainText
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
}
