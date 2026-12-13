import QtQuick
import QtQuick.Controls as C
import qs.Commons as Commons

// Dark, labelled text field for island forms (quick add).
C.TextField {
    id: f
    property string label: ""
    property color ring: Commons.Color.accent
    signal submit()
    signal cancel()
    signal edited()
    font.family: Commons.Style.font.family
    font.pixelSize: 12
    color: "#f5f5f7"
    placeholderTextColor: "#636366"
    selectByMouse: true
    leftPadding: 10; rightPadding: 10; topPadding: 16; bottomPadding: 4
    implicitHeight: 38
    background: Rectangle {
        radius: 10; color: "#18181a"
        border.width: f.activeFocus ? 1 : 0; border.color: f.ring
        Text {
            x: 10; y: 3
            text: f.label
            font.family: Commons.Style.font.family
            font.pixelSize: 8; font.weight: Font.DemiBold
            color: Commons.Color.muted
            textFormat: Text.PlainText
        }
    }
    onTextEdited: f.edited()
    Keys.onReturnPressed: f.submit()
    Keys.onEnterPressed: f.submit()
    Keys.onEscapePressed: f.cancel()
}
