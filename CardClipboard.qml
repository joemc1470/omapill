import QtQuick
import QtQuick.Controls as C

// Clipboard history: search, preview images, copy, encrypted pins, forget.
Card {
    id: card
    title: "Clipboard"
    icon: "content_paste"
    property var shelf: null
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    property string search: ""
    property string previewId: ""
    property string previewUrl: ""
    Connections {
        target: card.shelf ? card.shelf.service : null
        function onPreviewReady(identity, url) { card.previewId = identity; card.previewUrl = url; }
    }
    Column {
        anchors.fill: parent
        spacing: 6
        Rectangle {
            width: parent.width; height: 26; radius: 13; color: "#1c1c1e"
            Glyph { id: sIcon; x: 8; anchors.verticalCenter: parent.verticalCenter; text: "search"; size: 14; color: "#8e8e93" }
            TextInput {
                id: field
                anchors.left: sIcon.right; anchors.leftMargin: 6; anchors.right: parent.right; anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                color: "#f5f5f7"; font.family: "Noto Sans"; font.pixelSize: 11; clip: true
                selectByMouse: true
                onTextChanged: { card.search = text; card.shelf.interacted(); }
                IslandText { visible: !field.text; text: "Search clipboard"; font.pixelSize: 11; secondary: true; anchors.verticalCenter: parent.verticalCenter }
            }
        }
        Flickable {
            id: flick
            width: parent.width; height: parent.height - 32
            contentHeight: col.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
            Column {
                id: col
                width: flick.width - 6
                spacing: 4
                PillText { width: parent.width; text: card.snapshot.clipboardStatus || "Recent entries stay in memory. Pins are encrypted in your keyring."; font.pixelSize: 10; color: "#8e8e93" }
                Repeater {
                    model: (card.snapshot.clipboard || []).filter(e => !card.search || e.preview.toLowerCase().includes(card.search.toLowerCase()))
                    Rectangle {
                        id: clipRow
                        required property var modelData
                        width: col.width; radius: 9
                        height: clipCol.implicitHeight + 10
                        color: clipHover.hovered ? "#1f1f22" : "#18181a"
                        HoverHandler { id: clipHover }
                        Column {
                            id: clipCol
                            x: 8; y: 5; width: parent.width - 16; spacing: 3
                            Item {
                                width: parent.width; height: Math.max(prev.implicitHeight, 24)
                                PillText { id: prev; anchors.left: parent.left; anchors.right: acts.left; anchors.rightMargin: 4; text: (clipRow.modelData.pinned ? "★ " : "") + clipRow.modelData.preview; maximumLineCount: 3; elide: Text.ElideRight }
                                Row {
                                    id: acts
                                    anchors.right: parent.right; anchors.top: parent.top
                                    IconButton { icon: "image"; size: 24; iconSize: 14; visible: clipRow.modelData.mime.startsWith("image/"); Accessible.name: "Preview"; onClicked: card.shelf.act("clipboard.preview", {id: clipRow.modelData.id}) }
                                    IconButton { icon: "content_copy"; size: 24; iconSize: 14; Accessible.name: "Copy"; onClicked: card.shelf.act("clipboard.copy", {id: clipRow.modelData.id}) }
                                    IconButton { icon: "push_pin"; size: 24; iconSize: 14; filled: clipRow.modelData.pinned; active: clipRow.modelData.pinned; Accessible.name: clipRow.modelData.pinned ? "Unpin" : "Pin"
                                                 onClicked: card.shelf.act("clipboard.pin", {id: clipRow.modelData.id, pinned: !clipRow.modelData.pinned}) }
                                    IconButton { icon: "delete"; size: 24; iconSize: 14; Accessible.name: "Forget"; onClicked: card.shelf.act("clipboard.delete", {id: clipRow.modelData.id}) }
                                }
                            }
                            Image { width: parent.width; height: visible ? 110 : 0; visible: card.previewId === clipRow.modelData.id; source: visible ? card.previewUrl : ""; fillMode: Image.PreserveAspectFit }
                        }
                    }
                }
            }
        }
    }
}
