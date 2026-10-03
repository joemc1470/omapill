import QtQuick
import QtQuick.Controls as C
import QtQuick.Dialogs

// File Tray: drop-in files, drag out, open/copy/Taildrop/pin/remove, downloads.
Card {
    id: card
    title: card.small ? "" : "File Tray"
    icon: "folder"
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property int fileCount: (card.snapshot.files || []).length
    property string sendingFile: ""
    function uri(path) { return "file://" + path.split("/").map(encodeURIComponent).join("/"); }
    function bytes(n) { return n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.round((n || 0) / 1024) + " KB"; }
    extras: [
        IconButton { icon: "add"; size: 26; iconSize: 17; label: ""; visible: !card.small; Accessible.name: "Add files"; onClicked: { card.shelf.interacted(); picker.open(); } },
        IconButton { icon: "download"; size: 26; iconSize: 17; visible: !card.small; Accessible.name: "Receive Taildrop"; onClicked: card.shelf.act("taildrop.receive") }
    ]
    FileDialog {
        id: picker
        title: "Add files to the tray"
        fileMode: FileDialog.OpenFiles
        onAccepted: card.shelf.act("files.add", {files: selectedFiles.map(x => x.toString())})
    }
    // Small: just the folder icon and a count badge; tap opens the picker.
    Item {
        anchors.fill: parent
        visible: card.small
        Glyph { id: bigIcon; anchors.centerIn: parent; anchors.verticalCenterOffset: -8; text: "folder"; size: 34; color: "#0a84ff" }
        IslandText { anchors.top: bigIcon.bottom; anchors.topMargin: 4; anchors.horizontalCenter: parent.horizontalCenter
                     text: card.fileCount; font.pixelSize: 16; font.weight: Font.DemiBold }
        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { card.shelf.interacted(); picker.open(); } }
    }
    Flickable {
        visible: !card.small
        id: flick
        anchors.fill: parent
        contentHeight: col.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
        Column {
            id: col
            width: flick.width - 6
            spacing: 6
            PillText { width: parent.width; visible: text !== ""; text: card.snapshot.notice || ""; color: "#30d158" }
            Repeater {
                model: card.snapshot.downloads || []
                Column {
                    required property var modelData
                    width: col.width; spacing: 3
                    IslandText { width: parent.width; text: parent.modelData.name + " · " + parent.modelData.state; font.pixelSize: 10 }
                    Rectangle {
                        width: parent.width; height: 4; radius: 2; color: "#3a3a3c"
                        readonly property bool known: parent.modelData.total > 0
                        Rectangle { height: parent.height; radius: 2; color: "#0a84ff"; width: parent.known ? parent.width * Math.min(1, (parent.parent.modelData.received || 0) / parent.parent.modelData.total) : parent.width * 0.3 }
                    }
                    IslandText { text: card.bytes(parent.modelData.received) + (parent.modelData.speed !== null && parent.modelData.speed !== undefined ? " · " + card.bytes(parent.modelData.speed) + "/s" : ""); font.pixelSize: 10; secondary: true }
                }
            }
            Repeater {
                model: card.snapshot.files || []
                Column {
                    id: fileRow
                    required property var modelData
                    width: col.width; spacing: 3
                    Rectangle {
                        width: parent.width; height: 30; radius: 9
                        color: rowHover.hovered ? "#1f1f22" : "transparent"
                        HoverHandler { id: rowHover }
                        Glyph { id: fileIcon; x: 4; anchors.verticalCenter: parent.verticalCenter; text: fileRow.modelData.exists ? "description" : "error"; size: 16; color: fileRow.modelData.exists ? "#0a84ff" : "#ff453a" }
                        IslandText {
                            anchors.left: fileIcon.right; anchors.leftMargin: 6; anchors.right: actions.left; anchors.rightMargin: 4
                            anchors.verticalCenter: parent.verticalCenter
                            text: (fileRow.modelData.pinned ? "★ " : "") + fileRow.modelData.name + (fileRow.modelData.exists ? "" : " · missing")
                            font.pixelSize: 11
                        }
                        // Drag the file out of the tray into any app.
                        Item {
                            id: dragItem
                            Drag.dragType: Drag.Automatic
                            Drag.supportedActions: Qt.CopyAction
                            Drag.mimeData: ({"text/uri-list": card.uri(fileRow.modelData.path) + "\r\n"})
                            Drag.active: dragArea.drag.active
                        }
                        MouseArea {
                            id: dragArea
                            anchors.left: parent.left; anchors.right: actions.left; height: parent.height
                            enabled: fileRow.modelData.exists
                            drag.target: dragItem
                            cursorShape: Qt.OpenHandCursor
                        }
                        Row {
                            id: actions
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            spacing: 0
                            IconButton { icon: "open_in_new"; size: 24; iconSize: 14; enabled: fileRow.modelData.exists; Accessible.name: "Open"; onClicked: card.shelf.act("files.open", {id: fileRow.modelData.id}) }
                            IconButton { icon: "content_copy"; size: 24; iconSize: 14; enabled: fileRow.modelData.exists; Accessible.name: "Copy"; onClicked: card.shelf.act("files.copy", {id: fileRow.modelData.id}) }
                            IconButton { icon: "send"; size: 24; iconSize: 14; enabled: fileRow.modelData.exists; Accessible.name: "Taildrop"; active: card.sendingFile === fileRow.modelData.id
                                         onClicked: { if (card.sendingFile === fileRow.modelData.id) card.sendingFile = ""; else { card.sendingFile = fileRow.modelData.id; card.shelf.act("taildrop.targets"); } } }
                            IconButton { icon: "push_pin"; size: 24; iconSize: 14; filled: fileRow.modelData.pinned; active: fileRow.modelData.pinned; Accessible.name: fileRow.modelData.pinned ? "Unpin" : "Pin"
                                         onClicked: card.shelf.act("files.pin", {id: fileRow.modelData.id, pinned: !fileRow.modelData.pinned}) }
                            IconButton { icon: "close"; size: 24; iconSize: 14; Accessible.name: "Remove"; onClicked: card.shelf.act("files.remove", {id: fileRow.modelData.id}) }
                        }
                    }
                    Flow {
                        width: parent.width; spacing: 4
                        visible: card.sendingFile === fileRow.modelData.id
                        IslandText { text: "Send to:"; font.pixelSize: 10; secondary: true; height: 24 }
                        Repeater {
                            model: card.snapshot.targets || []
                            PillButton { required property var modelData; text: modelData.name; onClicked: { card.shelf.act("taildrop.send", {id: fileRow.modelData.id, target: modelData.id}); card.sendingFile = ""; } }
                        }
                        IslandText { visible: !(card.snapshot.targets || []).length; text: "No eligible Taildrop devices."; font.pixelSize: 10; secondary: true; height: 24 }
                    }
                }
            }
            PillText { visible: !(card.snapshot.files || []).length; width: parent.width; text: "Drop files on the island to keep them here. Screenshots arrive automatically."; color: "#8e8e93" }
        }
    }
}
