import QtQuick
import QtQuick.Controls as C
import qs.Commons
import qs.Commons as Commons

// Clipboard history: search, live preview, click-to-copy, progressive disclosure actions,
// and a real 2-column Wide (W) split list + text/image preview pane.
Card {
    id: card
    title: "Clipboard"
    icon: "content_paste"
    property var shelf: null
    property string cardSize: "m"
    readonly property bool wide: cardSize === "w"
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    property string search: ""
    property string selectedId: ""
    property string previewId: ""
    property string previewUrl: ""

    readonly property var filtered: (card.snapshot.clipboard || []).filter(e => !card.search || String(e.preview || "").toLowerCase().includes(card.search.toLowerCase()))
    readonly property var selectedEntry: filtered.find(e => e.id === selectedId) || (filtered.length ? filtered[0] : null)

    function focusSearch() { field.forceActiveFocus(); }
    function selectEntry(entry) {
        if (!entry) return;
        selectedId = entry.id;
        if (entry.mime && entry.mime.startsWith("image/") && previewId !== entry.id) {
            card.shelf.act("clipboard.preview", {id: entry.id});
        }
    }

    Connections {
        target: card.shelf ? card.shelf.service : null
        function onPreviewReady(identity, url) { card.previewId = identity; card.previewUrl = url; }
    }

    Item {
        anchors.fill: parent

        // Left pane (full width in M, 55% split in W)
        Column {
            id: listPane
            width: card.wide ? Math.round(parent.width * 0.54) : parent.width
            height: parent.height
            spacing: 6

            Rectangle {
                width: parent.width; height: 26; radius: 13; color: "#1c1c1e"
                border.width: field.activeFocus ? 1 : 0; border.color: Commons.Color.accent
                Glyph { id: sIcon; x: 8; anchors.verticalCenter: parent.verticalCenter; text: "search"; size: 14; color: Commons.Color.muted }
                TextInput {
                    id: field
                    anchors.left: sIcon.right; anchors.leftMargin: 6; anchors.right: parent.right; anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    color: "#f5f5f7"; font.family: Commons.Style.font.family; font.pixelSize: 11; clip: true
                    selectByMouse: true
                    onTextChanged: { card.search = text; card.shelf.interacted(); }
                    IslandText { visible: !field.text; text: "Search clipboard (/)"; font.pixelSize: 11; secondary: true; anchors.verticalCenter: parent.verticalCenter }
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
                    PillText { width: parent.width; visible: !card.filtered.length; text: card.snapshot.clipboardStatus || "Recent large items use a private temp cache; pins are encrypted with your keyring."; font.pixelSize: 10; color: Commons.Color.muted }
                    Repeater {
                        model: card.filtered
                        Rectangle {
                            id: clipRow
                            required property var modelData
                            readonly property bool isSelected: card.wide && card.selectedEntry && card.selectedEntry.id === modelData.id
                            readonly property bool revealActions: clipHover.hovered || clipRow.activeFocus || actsHover.hovered
                            width: col.width; radius: 9
                            height: clipCol.implicitHeight + 10
                            color: isSelected ? "#242429" : (clipHover.hovered ? "#1f1f22" : "#18181a")
                            border.width: clipRow.activeFocus ? 1 : (isSelected ? 1 : 0)
                            border.color: clipRow.activeFocus ? Commons.Color.accent : "#3a3a3c"
                            activeFocusOnTab: true
                            Accessible.role: Accessible.Button
                            Accessible.name: "Copy clipboard entry: " + modelData.preview
                            Keys.onReturnPressed: card.shelf.act("clipboard.copy", {id: clipRow.modelData.id})
                            Keys.onSpacePressed: card.shelf.act("clipboard.copy", {id: clipRow.modelData.id})
                            HoverHandler { id: clipHover }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: {
                                    if (card.wide) card.selectEntry(clipRow.modelData);
                                    card.shelf.act("clipboard.copy", {id: clipRow.modelData.id});
                                }
                            }
                            Column {
                                id: clipCol
                                x: 8; y: 5; width: parent.width - 16; spacing: 3
                                Item {
                                    width: parent.width; height: Math.max(prev.implicitHeight, 22)
                                    PillText {
                                        id: prev
                                        anchors.left: parent.left
                                        anchors.right: clipRow.revealActions ? acts.left : parent.right
                                        anchors.rightMargin: clipRow.revealActions ? 4 : 0
                                        text: (clipRow.modelData.pinned ? "★ " : "") + clipRow.modelData.preview
                                        maximumLineCount: card.wide ? 2 : 3
                                        elide: Text.ElideRight
                                    }
                                    Row {
                                        id: acts
                                        anchors.right: parent.right; anchors.top: parent.top
                                        visible: clipRow.revealActions
                                        HoverHandler { id: actsHover }
                                        IconButton { icon: "image"; size: 22; iconSize: 13; visible: !card.wide && clipRow.modelData.mime.startsWith("image/"); Accessible.name: "Preview"; onClicked: card.shelf.act("clipboard.preview", {id: clipRow.modelData.id}) }
                                        IconButton { icon: "content_copy"; size: 22; iconSize: 13; Accessible.name: "Copy"; onClicked: card.shelf.act("clipboard.copy", {id: clipRow.modelData.id}) }
                                        IconButton { icon: "push_pin"; size: 22; iconSize: 13; filled: clipRow.modelData.pinned; active: clipRow.modelData.pinned; Accessible.name: clipRow.modelData.pinned ? "Unpin" : "Pin"
                                                     onClicked: card.shelf.act("clipboard.pin", {id: clipRow.modelData.id, pinned: !clipRow.modelData.pinned}) }
                                        IconButton { icon: "delete"; size: 22; iconSize: 13; Accessible.name: "Forget"; onClicked: card.shelf.act("clipboard.delete", {id: clipRow.modelData.id}) }
                                    }
                                }
                                Image {
                                    width: parent.width; height: visible ? 110 : 0
                                    visible: !card.wide && card.previewId === clipRow.modelData.id
                                    source: visible ? card.previewUrl : ""
                                    fillMode: Image.PreserveAspectFit
                                }
                            }
                        }
                    }
                }
            }
        }

        // Right pane (Wide W only): live text / image preview + quick actions
        Rectangle {
            visible: card.wide
            anchors.left: listPane.right; anchors.leftMargin: 10
            anchors.right: parent.right
            height: parent.height
            radius: 12; color: "#161618"; border.color: "#242426"

            Item {
                anchors.fill: parent; anchors.margins: 10
                visible: !!card.selectedEntry

                Row {
                    id: prevHead
                    width: parent.width; height: 22; spacing: 6
                    IslandText {
                        text: card.selectedEntry ? (card.selectedEntry.mime || "text/plain") : ""
                        font.pixelSize: 10; font.weight: Font.DemiBold; secondary: true
                        width: parent.width - prevBtns.implicitWidth - 6
                        anchors.verticalCenter: parent.verticalCenter
                    }
                    Row {
                        id: prevBtns; spacing: 2
                        IconButton { icon: "content_copy"; size: 22; iconSize: 13; Accessible.name: "Copy"; onClicked: if (card.selectedEntry) card.shelf.act("clipboard.copy", {id: card.selectedEntry.id}) }
                        IconButton { icon: "push_pin"; size: 22; iconSize: 13; filled: !!(card.selectedEntry && card.selectedEntry.pinned); active: !!(card.selectedEntry && card.selectedEntry.pinned); Accessible.name: "Pin"
                                     onClicked: if (card.selectedEntry) card.shelf.act("clipboard.pin", {id: card.selectedEntry.id, pinned: !card.selectedEntry.pinned}) }
                        IconButton { icon: "delete"; size: 22; iconSize: 13; Accessible.name: "Delete"; onClicked: if (card.selectedEntry) card.shelf.act("clipboard.delete", {id: card.selectedEntry.id}) }
                    }
                }

                Item {
                    anchors.top: prevHead.bottom; anchors.topMargin: 6
                    anchors.bottom: parent.bottom; width: parent.width
                    Image {
                        anchors.fill: parent
                        visible: !!(card.selectedEntry && card.selectedEntry.mime && card.selectedEntry.mime.startsWith("image/") && card.previewId === card.selectedEntry.id)
                        source: visible ? card.previewUrl : ""
                        fillMode: Image.PreserveAspectFit
                    }
                    PillButton {
                        anchors.centerIn: parent
                        visible: !!(card.selectedEntry && card.selectedEntry.mime && card.selectedEntry.mime.startsWith("image/") && card.previewId !== card.selectedEntry.id)
                        text: "Load image preview"
                        onClicked: card.shelf.act("clipboard.preview", {id: card.selectedEntry.id})
                    }
                    Flickable {
                        anchors.fill: parent
                        visible: !(card.selectedEntry && card.selectedEntry.mime && card.selectedEntry.mime.startsWith("image/"))
                        contentHeight: fullPreview.implicitHeight; clip: true
                        boundsBehavior: Flickable.StopAtBounds
                        PillText {
                            id: fullPreview
                            width: parent.width
                            text: card.selectedEntry ? (card.selectedEntry.preview || "") : ""
                            font.pixelSize: 11; color: "#e5e5ea"
                        }
                    }
                }
            }

            IslandText {
                anchors.centerIn: parent
                visible: !card.selectedEntry
                text: "Select an entry to preview"
                secondary: true; font.pixelSize: 11
            }
        }
    }
}
