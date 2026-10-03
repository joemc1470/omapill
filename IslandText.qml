import QtQuick

Text {
    property bool secondary: false
    color: secondary ? "#8e8e93" : "#f5f5f7"
    font.family: "Noto Sans"
    font.pixelSize: 12
    textFormat: Text.PlainText
    elide: Text.ElideRight
    verticalAlignment: Text.AlignVCenter
}
