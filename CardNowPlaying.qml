import QtQuick
import Quickshell.Services.Mpris
import Quickshell.Services.Pipewire

// Droppy "Now Playing": art, title/artist, waveform, progress, transport, output device.
Card {
    id: card
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property var service: shelf ? shelf.service : null
    readonly property var player: service ? service.player : null
    readonly property var players: service ? service.players : []
    readonly property real length: player && player.lengthSupported ? player.length : 0
    property real position: 0
    property bool outputs: false
    function stamp(s) { s = Math.max(0, Math.floor(s)); const m = Math.floor(s / 60); return m + ":" + String(s % 60).padStart(2, "0"); }
    function sync() { position = player && player.positionSupported ? player.position : 0; }
    onPlayerChanged: sync()
    // MPRIS position is not pushed; poll it while visible.
    Timer {
        interval: 1000; repeat: true; triggeredOnStart: true
        running: card.visible && !!card.player
        onTriggered: { if (card.player) card.player.positionChanged(); card.sync(); }
    }
    Connections { target: card.player; function onPositionChanged() { card.sync(); } ignoreUnknownSignals: true }
    readonly property var sinks: Pipewire.nodes.values.filter(n => n && n.isSink && !n.isStream && n.audio)
    function sinkLabel(n) { return n.nickname || n.description || n.properties?.["node.description"] || n.name || "Output"; }
    PwObjectTracker { objects: card.sinks }

    // Small: just the art and a play/pause button.
    Item {
        anchors.fill: parent
        visible: card.small
        Rectangle {
            anchors.centerIn: parent; anchors.verticalCenterOffset: -10
            width: Math.min(parent.width, parent.height) - 36; height: width; radius: 12
            color: "#2c2c2e"; clip: true
            Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(128, 128) }
            Glyph { anchors.centerIn: parent; text: "music_note"; size: 24; color: "#8e8e93"; visible: !card.player?.trackArtUrl }
        }
        IconButton { anchors.horizontalCenter: parent.horizontalCenter; anchors.bottom: parent.bottom
                     icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 30; iconSize: 22; enabled: !!card.player
                     onClicked: { card.service.playPause(); card.shelf.interacted(); } }
    }

    Item {
        anchors.fill: parent
        visible: !card.small
        // Art
        Rectangle {
            id: art
            width: 62; height: 62; radius: 12
            color: "#2c2c2e"; clip: true
            Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(128, 128) }
            Glyph { anchors.centerIn: parent; text: "music_note"; size: 28; color: "#8e8e93"; visible: !card.player?.trackArtUrl }
        }
        Column {
            anchors.left: art.right; anchors.leftMargin: 12
            anchors.right: wave.left; anchors.rightMargin: 8
            anchors.verticalCenter: art.verticalCenter
            spacing: 2
            IslandText { width: parent.width; text: card.player?.trackTitle || "Nothing playing"; font.pixelSize: 14; font.weight: Font.DemiBold }
            IslandText { width: parent.width; secondary: true; text: card.player ? (card.player.trackArtist || card.player.identity) : "Start music in any MPRIS player" }
            // Player switcher (replaces the old combo box) when several players exist.
            Rectangle {
                visible: card.players.length > 1
                height: 18; width: pl.implicitWidth + 16; radius: 9; color: "#2c2c2e"
                IslandText { id: pl; anchors.centerIn: parent; text: (card.player?.identity || "Player") + "  ⇄"; font.pixelSize: 10; color: "#d1d1d6" }
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: {
                        const i = card.players.indexOf(card.player);
                        card.service.selectedPlayer = card.players[(i + 1) % card.players.length].dbusName;
                        card.shelf.interacted();
                    }
                }
            }
        }
        Waveform { id: wave; anchors.right: parent.right; anchors.top: art.top; anchors.topMargin: 4; playing: !!card.player && card.player.isPlaying; maxHeight: 16 }

        // Progress
        Item {
            id: progress
            anchors.top: art.bottom; anchors.topMargin: 10
            width: parent.width; height: 14
            IslandText { id: el; anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter; text: card.stamp(card.position); font.pixelSize: 10; secondary: true; font.features: ({"tnum": 1}) }
            IslandText { id: rem; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; text: card.length > 0 ? "-" + card.stamp(card.length - card.position) : "--:--"; font.pixelSize: 10; secondary: true; font.features: ({"tnum": 1}) }
            Rectangle {
                id: track
                anchors.left: el.right; anchors.leftMargin: 8; anchors.right: rem.left; anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                height: 4; radius: 2; color: "#3a3a3c"
                Rectangle { height: parent.height; radius: 2; color: "#f5f5f7"; width: card.length > 0 ? parent.width * Math.min(1, card.position / card.length) : 0; Behavior on width { NumberAnimation { duration: 250 } } }
                MouseArea {
                    anchors.fill: parent; anchors.margins: -6
                    enabled: !!card.player && card.player.canSeek && card.length > 0
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: mouse => { card.player.position = Math.max(0, Math.min(1, (mouse.x - 6) / track.width)) * card.length; card.sync(); card.shelf.interacted(); }
                }
            }
        }

        // Transport
        Row {
            anchors.top: progress.bottom; anchors.topMargin: 6
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 8
            IconButton { icon: "shuffle"; size: 30; iconSize: 17; enabled: !!card.player && card.player.shuffleSupported; active: !!card.player && card.player.shuffle; tint: "#d1d1d6"
                         onClicked: { card.player.shuffle = !card.player.shuffle; card.shelf.interacted(); } }
            IconButton { icon: "skip_previous"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoPrevious; onClicked: { card.service.previous(); card.shelf.interacted(); } }
            IconButton { icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 38; iconSize: 32; enabled: !!card.player; onClicked: { card.service.playPause(); card.shelf.interacted(); } }
            IconButton { icon: "skip_next"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoNext; onClicked: { card.service.next(); card.shelf.interacted(); } }
            IconButton { icon: card.player && card.player.loopState === MprisLoopState.Track ? "repeat_one" : "repeat"; size: 30; iconSize: 17; tint: "#d1d1d6"
                         enabled: !!card.player && card.player.loopSupported; active: !!card.player && card.player.loopState !== MprisLoopState.None
                         onClicked: {
                             const s = card.player.loopState;
                             card.player.loopState = s === MprisLoopState.None ? MprisLoopState.Playlist : (s === MprisLoopState.Playlist ? MprisLoopState.Track : MprisLoopState.None);
                             card.shelf.interacted();
                         } }
            IconButton { icon: "speaker"; size: 30; iconSize: 17; tint: "#d1d1d6"; active: card.outputs; enabled: card.sinks.length > 0
                         onClicked: { card.outputs = !card.outputs; card.shelf.interacted(); } }
        }

        // Output device picker (overlays the card body).
        Rectangle {
            visible: card.outputs
            anchors.fill: parent
            radius: 12; color: "#1c1c1e"; border.color: "#2c2c2e"
            Column {
                anchors.fill: parent; anchors.margins: 8; spacing: 2
                Row {
                    width: parent.width; height: 24
                    IslandText { text: "Output"; font.pixelSize: 11; font.weight: Font.DemiBold; width: parent.width - 24; secondary: true; anchors.verticalCenter: parent.verticalCenter }
                    IconButton { icon: "close"; size: 22; iconSize: 14; onClicked: card.outputs = false }
                }
                Repeater {
                    model: card.sinks
                    Rectangle {
                        required property var modelData
                        width: parent.width; height: 26; radius: 8
                        readonly property bool current: Pipewire.defaultAudioSink === modelData
                        color: sinkMouse.containsMouse ? "#2c2c2e" : "transparent"
                        Row {
                            anchors.fill: parent; anchors.leftMargin: 6; spacing: 6
                            Glyph { text: parent.parent.current ? "check" : "speaker"; size: 14; color: parent.parent.current ? "#30d158" : "#8e8e93"; anchors.verticalCenter: parent.verticalCenter }
                            IslandText { text: card.sinkLabel(modelData); width: parent.width - 30; font.pixelSize: 11; anchors.verticalCenter: parent.verticalCenter }
                        }
                        MouseArea { id: sinkMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                    onClicked: { Pipewire.preferredDefaultAudioSink = modelData; card.outputs = false; card.shelf.interacted(); } }
                    }
                }
            }
        }
    }
}
