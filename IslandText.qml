import QtQuick
import qs.Commons as Commons

Text {
    property bool secondary: false
    color: secondary ? Commons.Color.muted : "#f5f5f7"
    font.family: Commons.Style.font.family
    font.pixelSize: 12
    textFormat: Text.PlainText
    elide: Text.ElideRight
    verticalAlignment: Text.AlignVCenter
}
