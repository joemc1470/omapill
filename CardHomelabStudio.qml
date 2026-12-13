import QtQuick
import QtQuick.Controls as C
import qs.Commons
import qs.Commons as Commons

// Opt-in Homelab & Studio card:
// - 5x 3D Printers (progress bars, ETA, alerts)
// - 1-tap HA Studio/Bar Lights (homelab.toggleLight)
// - OBS Studio LIVE/REC status + Scene/Mic controls (obs.action)
// - Unraid / Tailscale compact glance
Card {
    id: card
    title: "Homelab & Studio"
    icon: "precision_manufacturing"
    property var shelf: null
    property string cardSize: "m"
    readonly property bool wide: cardSize === "w"
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property var homelab: snapshot.homelab || ({enabled: false, printers: [], lights: [], obs: {}, unraid: {}})
    readonly property var printers: Array.isArray(homelab.printers) ? homelab.printers : []
    readonly property var lights: Array.isArray(homelab.lights) ? homelab.lights : []
    readonly property var obs: homelab.obs || ({connected: false, streaming: false, recording: false, timecode: "", scene: "", scenes: [], micMuted: false})
    readonly property var unraid: homelab.unraid || ({status: "", arrayPct: 0})

    function printerColor(p) {
        if (!p) return "#636366";
        if (p.alert) return "#ff453a";
        const s = String(p.state || "").toLowerCase();
        if (s === "printing" || s === "running") return "#30d158";
        if (s === "paused" || s === "warming") return "#ff9f0a";
        return "#636366";
    }

    extras: [
        Rectangle {
            visible: !!card.obs.streaming || !!card.obs.recording
            anchors.verticalCenter: parent.verticalCenter
            height: 18; width: liveBadge.implicitWidth + 12; radius: 9
            color: "#ff453a"
            IslandText {
                id: liveBadge; anchors.centerIn: parent
                text: (card.obs.streaming ? "LIVE" : "REC") + (card.obs.timecode ? " " + card.obs.timecode : "")
                font.pixelSize: 9; font.weight: Font.Bold; color: "#ffffff"; font.features: ({"tnum": 1})
            }
        }
    ]

    Flickable {
        id: flick
        anchors.fill: parent
        contentHeight: mainFlow.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }

        Grid {
            id: mainFlow
            width: flick.width - 6
            columns: card.wide ? 2 : 1
            columnSpacing: 12
            rowSpacing: 8

            // Column 1: OBS Studio + Lights + Unraid glance
            Column {
                width: card.wide ? (mainFlow.width - 12) / 2 : mainFlow.width
                spacing: 6

                // OBS controls
                Rectangle {
                    width: parent.width; height: obsCol.implicitHeight + 12; radius: 10
                    color: "#18181a"; border.width: card.obs.streaming || card.obs.recording ? 1 : 0
                    border.color: "#ff453a"
                    Column {
                        id: obsCol; x: 8; y: 6; width: parent.width - 16; spacing: 5
                        Row {
                            width: parent.width; spacing: 6
                            Glyph { text: "podcasts"; size: 14; color: card.obs.connected ? "#30d158" : "#636366"; anchors.verticalCenter: parent.verticalCenter }
                            IslandText { text: card.obs.connected ? ("OBS · " + (card.obs.scene || "Ready")) : "OBS offline"; font.pixelSize: 11; font.weight: Font.DemiBold; width: parent.width - 116; anchors.verticalCenter: parent.verticalCenter }
                            IconButton {
                                icon: card.obs.micMuted ? "mic_off" : "mic"; size: 22; iconSize: 13
                                tint: card.obs.micMuted ? "#ff453a" : "#30d158"; enabled: !!card.obs.connected
                                Accessible.name: "Toggle OBS mic"
                                onClicked: card.shelf.act("obs.action", {action: "toggleMute"})
                            }
                            IconButton {
                                icon: "radio_button_checked"; size: 22; iconSize: 14
                                tint: card.obs.recording ? "#ff453a" : "#d1d1d6"; enabled: !!card.obs.connected
                                Accessible.name: "Toggle OBS recording"
                                onClicked: card.shelf.act("obs.action", {action: "toggleRecord"})
                            }
                            IconButton {
                                icon: "sensors"; size: 22; iconSize: 14
                                tint: card.obs.streaming ? "#ff453a" : "#d1d1d6"; enabled: !!card.obs.connected
                                Accessible.name: "Toggle OBS stream"
                                onClicked: card.shelf.act("obs.action", {action: "toggleStream"})
                            }
                        }
                        Flow {
                            width: parent.width; spacing: 4
                            visible: card.obs.connected && Array.isArray(card.obs.scenes) && card.obs.scenes.length > 0
                            Repeater {
                                model: (card.obs.scenes || []).slice(0, 6)
                                Rectangle {
                                    required property string modelData
                                    readonly property bool active: card.obs.scene === modelData
                                    width: scText.implicitWidth + 14; height: 20; radius: 10
                                    color: active ? Qt.rgba(Commons.Color.accent.r, Commons.Color.accent.g, Commons.Color.accent.b, 0.24) : "#242426"
                                    border.width: active ? 1 : 0; border.color: Commons.Color.accent
                                    IslandText { id: scText; anchors.centerIn: parent; text: modelData; font.pixelSize: 9; color: parent.active ? "#ffffff" : "#d1d1d6" }
                                    MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.shelf.act("obs.action", {action: "scene", scene: modelData}) }
                                }
                            }
                        }
                    }
                }

                // 1-tap HA Studio/Bar Lights
                Flow {
                    width: parent.width; spacing: 5
                    visible: card.lights.length > 0
                    Repeater {
                        model: card.lights
                        Rectangle {
                            id: lPill
                            required property var modelData
                            readonly property bool isOn: !!modelData.on
                            width: lRow.implicitWidth + 14; height: 24; radius: 12
                            color: isOn ? Qt.rgba(1, 0.84, 0.04, 0.22) : "#1c1c1e"
                            border.width: isOn || lPill.activeFocus ? 1 : 0
                            border.color: lPill.activeFocus ? Commons.Color.accent : "#ffd60a"
                            activeFocusOnTab: true
                            Keys.onReturnPressed: card.shelf.act("homelab.toggleLight", {entityId: lPill.modelData.entityId})
                            Keys.onSpacePressed: card.shelf.act("homelab.toggleLight", {entityId: lPill.modelData.entityId})
                            Row {
                                id: lRow; anchors.centerIn: parent; spacing: 4
                                Glyph { text: lPill.isOn ? "lightbulb" : "lightbulb_outline"; size: 13; color: lPill.isOn ? "#ffd60a" : "#8e8e93"; anchors.verticalCenter: parent.verticalCenter }
                                IslandText { text: lPill.modelData.name || "Light"; font.pixelSize: 10; color: lPill.isOn ? "#ffffff" : "#8e8e93"; anchors.verticalCenter: parent.verticalCenter }
                            }
                            MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.shelf.act("homelab.toggleLight", {entityId: lPill.modelData.entityId}) }
                        }
                    }
                }

                // Unraid / Tailscale footer glance
                Row {
                    width: parent.width; spacing: 6
                    visible: !!(card.unraid && card.unraid.status)
                    Glyph { text: "dns"; size: 13; color: /healthy|ok|started/i.test(card.unraid.status || "") ? "#30d158" : "#ff9f0a"; anchors.verticalCenter: parent.verticalCenter }
                    IslandText {
                        text: "Unraid · " + (card.unraid.status || "OK") + (card.unraid.arrayPct ? " · " + Math.round(card.unraid.arrayPct) + "% array" : "")
                        font.pixelSize: 10; secondary: true; anchors.verticalCenter: parent.verticalCenter
                    }
                }
            }

            // Column 2: 5x 3D Printers
            Column {
                width: card.wide ? (mainFlow.width - 12) / 2 : mainFlow.width
                spacing: 5

                Repeater {
                    model: card.printers.slice(0, 5)
                    Rectangle {
                        id: pRow
                        required property var modelData
                        readonly property real pct: Math.max(0, Math.min(100, Number(modelData.progress || 0)))
                        width: parent.width; height: 32; radius: 8
                        color: modelData.alert ? "#2a1212" : "#18181a"
                        border.width: modelData.alert ? 1 : 0; border.color: "#ff453a"
                        Column {
                            anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; anchors.topMargin: 4; anchors.bottomMargin: 4
                            spacing: 3
                            Row {
                                width: parent.width; spacing: 6
                                Rectangle { width: 6; height: 6; radius: 3; color: card.printerColor(pRow.modelData); anchors.verticalCenter: parent.verticalCenter }
                                IslandText { text: pRow.modelData.name || "Printer"; font.pixelSize: 10; font.weight: Font.DemiBold; width: parent.width - 96; anchors.verticalCenter: parent.verticalCenter }
                                IslandText {
                                    text: pRow.modelData.alert || (pRow.pct > 0 ? Math.round(pRow.pct) + "%" + (pRow.modelData.eta ? " · " + pRow.modelData.eta : "") : (pRow.modelData.state || "idle"))
                                    font.pixelSize: 9; secondary: !pRow.modelData.alert; color: pRow.modelData.alert ? "#ff6961" : "#d1d1d6"
                                    font.features: ({"tnum": 1}); anchors.verticalCenter: parent.verticalCenter
                                }
                            }
                            Rectangle {
                                width: parent.width; height: 3; radius: 1.5; color: "#2c2c2e"
                                Rectangle { height: parent.height; radius: 1.5; width: parent.width * (pRow.pct / 100.0); color: card.printerColor(pRow.modelData) }
                            }
                        }
                    }
                }

                PillText {
                    visible: !card.printers.length && !card.lights.length && !card.obs.connected
                    width: parent.width
                    text: "Enable OBS or Homelab in ⚙ Settings to see live 3D printers, studio lights, and OBS controls."
                    font.pixelSize: 10; color: Commons.Color.muted
                }
            }
        }
    }
}
