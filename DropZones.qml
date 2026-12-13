import QtQuick
import QtQuick.Shapes
import qs.Commons
import qs.Commons as Commons

// Smart File-Type DropZones:
// - Sends ALL dropped files (files[], not just files[0]) to Taildrop + pinned peers (X13, P14, iPhone, Tower).
// - Dynamically reveals contextual tiles aligned strictly with backend drop_actions.py:
//   * Images (.png/.jpg/.jpeg/.webp) -> OCR to Clipboard
//   * Strippable images (.png/.jpg/.jpeg, or .webp when exiftool/magick available) -> Strip EXIF
//   * Multiple files -> Zip & Copy
//   * .stl / .3mf / .obj -> Open in Slicer
// - Shows completion/error feedback ONLY when the matching RPC callback resolves.
// - Omarchy-native motion using Style.easeOut + Style.duration().
Item {
    id: root
    property var service: null
    property var snapshot: ({})
    property var urls: []
    property string hot: ""
    property string done: ""
    property string pendingOp: ""
    property string pendingId: ""
    property string pendingKind: ""
    property string classifyId: ""
    property string errorText: ""
    property bool stripAvailableFromBackend: false
    property var pickingFiles: []      // ALL dropped files waiting for a Taildrop target
    property bool targetTimedOut: false
    readonly property bool picking: pickingFiles.length > 0
    readonly property bool working: pendingOp !== ""
    readonly property bool busy: picking || working || done !== "" || errorText !== ""

    function extOf(u) {
        const raw = String(u || "");
        const decoded = raw.startsWith("file://") ? decodeURIComponent(raw) : raw;
        const clean = decoded.split("?")[0].toLowerCase();
        const dot = clean.lastIndexOf(".");
        return dot >= 0 ? clean.slice(dot) : "";
    }
    readonly property bool hasImages: urls.some(u => [".png", ".jpg", ".jpeg", ".webp"].indexOf(extOf(u)) >= 0)
    readonly property bool hasStripImages: urls.some(u => [".png", ".jpg", ".jpeg"].indexOf(extOf(u)) >= 0) || (hasImages && stripAvailableFromBackend)
    readonly property bool hasMulti: urls.length > 1
    readonly property bool hasModels: urls.some(u => [".stl", ".3mf", ".obj"].indexOf(extOf(u)) >= 0)

    readonly property var tilesModel: {
        const base = [
            {id: "tray", title: "Tray", sub: "Keep for later", icon: "move_to_inbox", tint: "#0a84ff"},
            {id: "copy", title: "Copy", sub: "Onto clipboard", icon: "content_copy", tint: "#30d158"},
            {id: "taildrop", title: "Taildrop", sub: urls.length > 1 ? "Send " + urls.length + " files" : "Send to device", icon: "cell_tower", tint: "#64d2ff"}
        ];
        if (hasImages) base.push({id: "ocr", title: "OCR", sub: "Text to clipboard", icon: "document_scanner", tint: "#bf5af2"});
        if (hasStripImages) base.push({id: "strip_compress", title: "Strip EXIF", sub: "Remove metadata", icon: "compress", tint: "#32d74b"});
        if (hasMulti) base.push({id: "zip", title: "Zip & Copy", sub: "Archive " + urls.length + " files", icon: "folder_zip", tint: "#ff9f0a"});
        if (hasModels) base.push({id: "slicer", title: "Slicer", sub: "Open 3D model", icon: "view_in_ar", tint: "#ff375f"});
        return base;
    }

    // Merge pinned peers (X13, P14, iPhone, Tower, or settings.pinnedPeers) with live Taildrop targets cleanly.
    readonly property var defaultPinnedPeers: ["X13", "P14", "iPhone", "Tower"]
    readonly property var pinnedPeerNames: {
        const custom = snapshot.settings && Array.isArray(snapshot.settings.pinnedPeers) ? snapshot.settings.pinnedPeers : [];
        return custom.length ? custom : defaultPinnedPeers;
    }
    readonly property var mergedTargets: {
        const live = Array.isArray(snapshot.targets) ? snapshot.targets : [];
        const byName = {};
        const out = [];
        for (let i = 0; i < live.length; i++) {
            const t = live[i];
            if (!t || !t.id) continue;
            byName[String(t.name || "").toLowerCase()] = t;
        }
        for (let i = 0; i < pinnedPeerNames.length; i++) {
            const p = pinnedPeerNames[i];
            const hit = byName[p.toLowerCase()];
            if (hit) {
                out.push({id: hit.id, name: hit.name, pinned: true});
                delete byName[p.toLowerCase()];
            } else {
                out.push({id: p.toLowerCase(), name: p, pinned: true});
            }
        }
        for (let i = 0; i < live.length; i++) {
            const t = live[i];
            if (t && t.id && byName[String(t.name || "").toLowerCase()]) {
                out.push({id: t.id, name: t.name, pinned: false});
            }
        }
        return out;
    }

    readonly property int preferredWidth: Math.min(780, Math.max(600, tilesModel.length * 148 + 48))
    readonly property int preferredHeight: picking ? 204 : 180
    readonly property int cornerRadius: 30
    signal dragInside()
    signal dragOutside()
    signal holdRequested()
    signal finished(int delayMs)

    readonly property string fileName: urls.length
        ? decodeURIComponent(String(urls[0]).split("/").pop()) + (urls.length > 1 ? "  +" + (urls.length - 1) + " more" : "")
        : ""

    function begin(list) {
        if (!busy) {
            urls = list.map(u => String(u));
            stripAvailableFromBackend = false;
            classifyId = (service && urls.length) ? String(service.command("drop.classify", {files: urls}) || "") : "";
        }
    }
    function reset() {
        urls = []; hot = ""; done = ""; pendingOp = ""; pendingId = ""; pendingKind = "";
        classifyId = ""; errorText = ""; stripAvailableFromBackend = false;
        pickingFiles = []; targetTimedOut = false; targetTimer.stop();
    }

    function accept(kind, list) {
        const files = (list && list.length ? list : urls).map(u => String(u));
        if (!service || !files.length || working) return;
        errorText = "";
        done = "";
        if (kind === "tray") {
            pendingOp = "files.add"; pendingKind = "tray";
            holdRequested();
            pendingId = String(service.command("files.add", {files: files}) || "");
            if (!pendingId) { pendingOp = ""; pendingKind = ""; }
        } else if (kind === "copy") {
            pendingOp = "files.copyPaths"; pendingKind = "copy";
            holdRequested();
            pendingId = String(service.command("files.copyPaths", {files: files}) || "");
            if (!pendingId) { pendingOp = ""; pendingKind = ""; }
        } else if (kind === "taildrop") {
            pickingFiles = files;
            targetTimedOut = false;
            targetTimer.restart();
            service.command("taildrop.targets");
            holdRequested();
        } else if (kind === "ocr" || kind === "strip_compress" || kind === "zip" || kind === "slicer") {
            pendingOp = "drop.action"; pendingKind = kind;
            holdRequested();
            pendingId = String(service.command("drop.action", {action: kind, files: files}) || "");
            if (!pendingId) { pendingOp = ""; pendingKind = ""; }
        }
    }

    function sendTaildrop(targetId) {
        if (!service || !pickingFiles.length || working) return;
        targetTimer.stop();
        errorText = "";
        done = "";
        pendingOp = "drop.action"; pendingKind = "sent";
        holdRequested();
        pendingId = String(service.command("drop.action", {action: "taildrop", files: pickingFiles, target: targetId}) || "");
        if (!pendingId) { pendingOp = ""; pendingKind = ""; }
        pickingFiles = [];
    }

    Connections {
        target: root.service
        function onActionResult(action, result, id) {
            const reqId = id !== undefined && id !== null ? String(id) : "";
            if (action === "drop.classify" && result && Array.isArray(result.actions)) {
                if (root.classifyId && reqId !== root.classifyId) return;
                root.classifyId = "";
                const stripAct = result.actions.find(a => a && a.id === "image.strip_compress");
                root.stripAvailableFromBackend = !!(stripAct && stripAct.available);
                return;
            }
            if (!root.pendingOp || action !== root.pendingOp) return;
            if (!root.pendingId || reqId !== root.pendingId) return;
            const kind = root.pendingKind;
            root.pendingOp = "";
            root.pendingId = "";
            root.pendingKind = "";
            if ((kind === "zip" || kind === "ocr") && result && result.copied === false) {
                root.done = "";
                root.errorText = "Clipboard copy failed";
                root.finished(2400);
                return;
            }
            root.errorText = "";
            root.done = kind;
            root.finished(1200);
        }
        function onActionFailed(action, err, id) {
            const reqId = id !== undefined && id !== null ? String(id) : "";
            if (action === "drop.classify" && root.classifyId && reqId === root.classifyId) {
                root.classifyId = "";
                return;
            }
            if (!root.pendingOp || action !== root.pendingOp) return;
            if (root.pendingId && reqId !== root.pendingId) return;
            root.pendingOp = "";
            root.pendingId = "";
            root.pendingKind = "";
            root.done = "";
            root.errorText = err || "Drop action failed";
            root.finished(2400);
        }
    }

    Timer {
        id: targetTimer
        interval: 4000; repeat: false
        onTriggered: if (root.picking && !(root.snapshot.targets || []).length) root.targetTimedOut = true
    }

    Row {
        x: 24; y: 14; height: 22; spacing: 8
        Glyph { text: "description"; size: 18; color: "#0a84ff"; anchors.verticalCenter: parent.verticalCenter }
        IslandText { text: root.fileName || "Drag files onto the island"; font.pixelSize: 13; font.weight: Font.DemiBold; width: root.width - 210; anchors.verticalCenter: parent.verticalCenter }
    }
    IslandText {
        anchors.right: parent.right; anchors.rightMargin: 24; y: 14; height: 22
        text: root.errorText !== "" ? root.errorText
            : root.working ? "Working…"
            : root.done === "tray" ? "Kept in the tray"
            : root.done === "copy" ? "Copied"
            : root.done === "ocr" ? "OCR copied"
            : root.done === "strip_compress" ? "EXIF stripped"
            : root.done === "zip" ? "Zipped & copied"
            : root.done === "slicer" ? "Opened in slicer"
            : root.done === "sent" ? "Sent via Taildrop"
            : (root.picking ? "Send " + root.pickingFiles.length + (root.pickingFiles.length === 1 ? " file" : " files") + " to…" : "Drop on a tile")
        color: root.errorText !== "" ? "#ff453a" : (root.done ? "#30d158" : Commons.Color.muted); font.pixelSize: 11
    }

    Row {
        id: tiles
        visible: !root.picking
        x: 24; y: 48
        spacing: 10
        Repeater {
            model: root.tilesModel
            Item {
                id: tile
                required property var modelData
                readonly property bool hot: root.hot === modelData.id || tileMouse.containsMouse
                readonly property bool isDone: root.done === modelData.id
                width: (root.width - 48 - (root.tilesModel.length - 1) * 10) / Math.max(1, root.tilesModel.length)
                height: 110
                Rectangle {
                    anchors.fill: parent; radius: 16
                    color: tile.hot ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(1, 1, 1, 0.025)
                    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
                }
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
                    scale: tile.hot ? 1.04 : 1.0
                    Behavior on scale { NumberAnimation { duration: Style.duration(140); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        width: 36; height: 36; radius: 10
                        color: Qt.rgba(Qt.color(tile.modelData.tint).r, Qt.color(tile.modelData.tint).g, Qt.color(tile.modelData.tint).b, 0.18)
                        Glyph { anchors.centerIn: parent; text: tile.isDone ? "check" : tile.modelData.icon; size: 20; color: tile.modelData.tint }
                    }
                    IslandText { anchors.horizontalCenter: parent.horizontalCenter; text: tile.modelData.title; font.pixelSize: 12; font.weight: Font.DemiBold }
                    IslandText { anchors.horizontalCenter: parent.horizontalCenter; text: tile.modelData.sub; font.pixelSize: 9; secondary: true }
                }
                DropArea {
                    anchors.fill: parent
                    onEntered: drag => { root.hot = tile.modelData.id; root.dragInside(); }
                    onExited: { if (root.hot === tile.modelData.id) root.hot = ""; }
                    onDropped: drop => { root.hot = ""; if (drop.hasUrls) { root.accept(tile.modelData.id, drop.urls); drop.acceptProposedAction(); } }
                }
                MouseArea {
                    id: tileMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    enabled: root.urls.length > 0 && !root.working && !root.done
                    onClicked: root.accept(tile.modelData.id)
                }
            }
        }
    }

    // Taildrop peer picker (pinned X13, P14, iPhone, Tower + live peers; sends ALL dropped files)
    Flow {
        visible: root.picking
        x: 24; y: 50; width: parent.width - 48
        spacing: 8
        Repeater {
            model: root.mergedTargets
            Rectangle {
                required property var modelData
                width: devRow.implicitWidth + 24; height: 52; radius: 14
                color: devMouse.containsMouse ? "#2c2c2e" : "#1c1c1e"
                border.color: modelData.pinned ? "#64d2ff" : "#3a3a3c"
                border.width: devMouse.containsMouse || modelData.pinned ? 1 : 0
                Row {
                    id: devRow
                    anchors.centerIn: parent; spacing: 8
                    Glyph {
                        text: /iphone|phone|android|pixel/i.test(modelData.name) ? "smartphone"
                            : (/tower|unraid|nas|server/i.test(modelData.name) ? "dns"
                            : (/ipad|tab/i.test(modelData.name) ? "tablet" : "computer"))
                        size: 19; color: "#64d2ff"; anchors.verticalCenter: parent.verticalCenter
                    }
                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        IslandText { text: modelData.name; font.pixelSize: 12; font.weight: Font.DemiBold }
                        IslandText { text: modelData.pinned ? "Pinned peer" : modelData.id; font.pixelSize: 9; secondary: true }
                    }
                }
                MouseArea {
                    id: devMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: root.sendTaildrop(modelData.id)
                }
            }
        }
        IslandText {
            visible: root.targetTimedOut && !(root.snapshot.targets || []).length
            text: "No live Taildrop peers responded — pinned targets still available."
            secondary: true; font.pixelSize: 10; height: 24
        }
        PillButton { text: "Cancel"; onClicked: { root.pickingFiles = []; root.finished(10); } }
    }
}
