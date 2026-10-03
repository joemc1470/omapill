import QtQuick
import QtQuick.Shapes

// NotchView "Drop" shelf: filename + three dashed targets — Tray, Copy, Taildrop.
Item {
    id: root
    property var service: null
    property var snapshot: ({})
    property var urls: []
    property string hot: ""            // tile under the drag
    property string done: ""           // "tray" | "copy" | "sent" after a drop
    property string picking: ""        // file url waiting for a Taildrop device
    readonly property bool busy: picking !== "" || done !== ""
    readonly property int preferredWidth: 600
    readonly property int preferredHeight: picking ? 196 : 176
    readonly property int cornerRadius: 30
    signal dragInside()
    signal dragOutside()
    signal holdRequested()
    signal finished(int delayMs)
    readonly property string fileName: urls.length ? decodeURIComponent(String(urls[0]).split("/").pop()) + (urls.length > 1 ? "  +" + (urls.length - 1) + " more" : "") : ""
    function begin(list) { if (!busy) { urls = list.map(u => String(u)); } }
    function reset() { urls = []; hot = ""; done = ""; picking = ""; }
    function accept(kind, list) {
        const files = (list && list.length ? list : urls).map(u => String(u));
        if (!service || !files.length) return;
        if (kind === "tray") { service.command("files.add", {files: files}); done = "tray"; finished(1100); }
        else if (kind === "copy") { service.command("files.copyPaths", {files: files}); done = "copy"; finished(1100); }
        else if (kind === "taildrop") { picking = files[0]; service.command("taildrop.targets"); holdRequested(); }
    }

    Row {
        x: 24; y: 14; height: 22; spacing: 8
        Glyph { text: "description"; size: 18; color: "#0a84ff"; anchors.verticalCenter: parent.verticalCenter }
        IslandText { text: root.fileName || "Drag a file onto the island"; font.pixelSize: 13; font.weight: Font.DemiBold; width: 360; anchors.verticalCenter: parent.verticalCenter }
    }
    IslandText {
        anchors.right: parent.right; anchors.rightMargin: 24; y: 14; height: 22
        text: root.done === "tray" ? "Kept in the tray" : root.done === "copy" ? "Copied" : root.done === "sent" ? "Sending…" : (root.picking ? "Choose a device" : "Drop on a tile")
        color: root.done ? "#30d158" : "#8e8e93"; font.pixelSize: 11
    }

    Row {
        id: tiles
        visible: !root.picking
        x: 24; y: 48
        spacing: 12
        Repeater {
            model: [{id: "tray", title: "Tray", sub: "Keep for later", icon: "move_to_inbox", tint: "#0a84ff"},
                    {id: "copy", title: "Copy", sub: "Onto the clipboard", icon: "content_copy", tint: "#30d158"},
                    {id: "taildrop", title: "Taildrop", sub: "Send to a device", icon: "cell_tower", tint: "#64d2ff"}]
            Item {
                id: tile
                required property var modelData
                readonly property bool hot: root.hot === modelData.id || tileMouse.containsMouse
                readonly property bool isDone: root.done === modelData.id
                width: (root.width - 48 - 24) / 3; height: 108
                Rectangle { anchors.fill: parent; radius: 16; color: tile.hot ? Qt.rgba(1, 1, 1, 0.07) : Qt.rgba(1, 1, 1, 0.025); Behavior on color { ColorAnimation { duration: 120 } } }
                Shape {
                    anchors.fill: parent
                    preferredRendererType: Shape.CurveRenderer
                    ShapePath {
                        strokeColor: tile.hot || tile.isDone ? tile.modelData.tint : "#48484a"
                        strokeWidth: 1.5
                        fillColor: "transparent"
                        strokeStyle: ShapePath.DashLine
                        dashPattern: [4, 3]
                        PathRectangle { x: 1; y: 1; width: tile.width - 2; height: tile.height - 2; radius: 16 }
                    }
                }
                Column {
                    anchors.centerIn: parent
                    spacing: 4
                    scale: tile.hot ? 1.06 : 1
                    Behavior on scale { NumberAnimation { duration: 140; easing.type: Easing.OutBack } }
                    Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 36; height: 36; radius: 10; color: Qt.rgba(tile.modelData.tint.r, tile.modelData.tint.g, tile.modelData.tint.b, 0.18)
                        Glyph { anchors.centerIn: parent; text: tile.isDone ? "check" : tile.modelData.icon; size: 20; color: tile.modelData.tint }
                    }
                    IslandText { anchors.horizontalCenter: parent.horizontalCenter; text: tile.modelData.title; font.pixelSize: 13; font.weight: Font.DemiBold }
                    IslandText { anchors.horizontalCenter: parent.horizontalCenter; text: tile.modelData.sub; font.pixelSize: 10; secondary: true }
                }
                DropArea {
                    anchors.fill: parent
                    onEntered: drag => { root.hot = tile.modelData.id; root.dragInside(); }
                    onExited: { if (root.hot === tile.modelData.id) root.hot = ""; }
                    onDropped: drop => { root.hot = ""; if (drop.hasUrls) { root.accept(tile.modelData.id, drop.urls); drop.acceptProposedAction(); } }
                }
                // Tap a tile to act on the last dragged file (e.g. after dropping into a gap).
                MouseArea { id: tileMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; enabled: root.urls.length > 0 && !root.done; onClicked: root.accept(tile.modelData.id) }
            }
        }
    }

    // Taildrop device picker after dropping on the Taildrop tile.
    Flow {
        visible: root.picking !== ""
        x: 24; y: 50; width: parent.width - 48
        spacing: 8
        Repeater {
            model: root.snapshot.targets || []
            Rectangle {
                required property var modelData
                width: devRow.implicitWidth + 28; height: 56; radius: 14
                color: devMouse.containsMouse ? "#2c2c2e" : "#1c1c1e"
                border.color: "#64d2ff"; border.width: devMouse.containsMouse ? 1 : 0
                Row {
                    id: devRow
                    anchors.centerIn: parent; spacing: 8
                    Glyph { text: /iphone|phone|android|pixel/i.test(modelData.name) ? "smartphone" : (/ipad|tab/i.test(modelData.name) ? "tablet" : "computer"); size: 20; color: "#64d2ff"; anchors.verticalCenter: parent.verticalCenter }
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        IslandText { text: modelData.name; font.pixelSize: 12; font.weight: Font.DemiBold }
                        IslandText { text: modelData.id; font.pixelSize: 10; secondary: true }
                    }
                }
                MouseArea { id: devMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                            onClicked: { root.service.command("taildrop.sendPath", {file: root.picking, target: modelData.id}); root.picking = ""; root.done = "sent"; root.finished(1300); } }
            }
        }
        IslandText { visible: !(root.snapshot.targets || []).length; text: "Looking for Taildrop devices…"; secondary: true; height: 56 }
        PillButton { text: "Cancel"; onClicked: { root.picking = ""; root.finished(10); } }
    }
}
