import QtQuick
import qs.Commons as Commons

// Rounded widget card on the shelf.
Rectangle {
    id: card
    property string title: ""
    property string icon: ""
    property bool danger: false
    default property alias content: body.data
    property alias extras: extraRow.data
    radius: 20
    color: danger ? "#1c0b0a" : "#121214"
    border.width: activeFocus ? 1.5 : 1
    border.color: danger ? "#ff453a" : (activeFocus ? Commons.Color.accent : "#1e1e21")
    Row {
        id: header
        visible: card.title !== ""
        x: 14; y: 10
        height: visible ? 22 : 0
        spacing: 6
        Glyph { text: card.icon; size: 14; visible: card.icon !== ""; color: card.danger ? "#ff6961" : Commons.Color.muted; anchors.verticalCenter: parent.verticalCenter }
        IslandText { text: card.title; font.pixelSize: 11; font.weight: Font.DemiBold; color: card.danger ? "#ff6961" : Commons.Color.muted; anchors.verticalCenter: parent.verticalCenter }
    }
    Row {
        id: extraRow
        anchors.right: parent.right; anchors.rightMargin: 8
        y: 6
        spacing: 2
    }
    Item {
        id: body
        anchors.fill: parent
        anchors.topMargin: header.visible ? 38 : 12
        anchors.leftMargin: 14; anchors.rightMargin: 14; anchors.bottomMargin: 12
    }
}
