import QtQuick
import QtQuick.Controls as C
import Quickshell.Services.Mpris
import Quickshell.Services.Pipewire
import qs.Commons
import qs.Commons as Commons

// Unified Now Playing + Plexamp card.
// Sizes: Small (S), Medium (M), and true 2-column Wide (W) with inline output selector.
// When Plexamp is enabled & active, reveals ♡ Like (with strict live-track verification)
// and Stations & Playlists drawer right inside Now Playing.
Card {
    id: card
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property bool wide: cardSize === "w"
    readonly property var service: shelf ? shelf.service : null
    readonly property var player: service ? service.player : null
    readonly property var players: service ? service.players : []
    readonly property bool plexampOn: shelf?.snapshot?.settings?.plexamp === true
    readonly property var info: shelf?.snapshot?.plexamp || ({available: false})
    readonly property bool isPlexamp: plexampOn && (!!player && (/plexamp/i.test(player.identity || "") || /plexamp/i.test(player.dbusName || "")) || info.available === true)
    // Strict live-track identity check before rating so we never rate a stale track.
    readonly property bool ratingMatches: info.available === true && !info.error && !!info.serverId && !!info.track?.ratingKey && !!player
        && player.trackTitle === info.track.title && player.trackArtist === info.track.artist && player.trackAlbum === info.track.album
    readonly property color plexTint: "#e5a00d"
    readonly property color barTint: isPlexamp ? plexTint : "#f5f5f7"
    readonly property real length: player && player.lengthSupported ? player.length : 0
    property real position: 0
    property bool outputs: false
    property bool picking: false

    function closeInner() {
        if (outputs) { outputs = false; return true; }
        if (picking) { picking = false; return true; }
        return false;
    }
    function stamp(s) { s = Math.max(0, Math.floor(s)); const m = Math.floor(s / 60); return m + ":" + String(s % 60).padStart(2, "0"); }
    function sync() { position = player && player.positionSupported ? player.position : 0; }
    onPlayerChanged: sync()

    Timer {
        interval: 1000; repeat: true; triggeredOnStart: true
        running: card.visible && !!card.player
        onTriggered: { if (card.player) card.player.positionChanged(); card.sync(); }
    }
    Connections { target: card.player; function onPositionChanged() { card.sync(); } ignoreUnknownSignals: true }

    readonly property var sinks: Pipewire.nodes.values.filter(n => n && n.isSink && !n.isStream && n.audio)
    function sinkLabel(n) { return n.nickname || n.description || n.properties?.["node.description"] || n.name || "Output"; }
    PwObjectTracker { objects: card.sinks }

    // ---- Small (1x1): album art + play/pause
    Item {
        anchors.fill: parent
        visible: card.small
        Rectangle {
            anchors.centerIn: parent; anchors.verticalCenterOffset: -10
            width: Math.min(parent.width, parent.height) - 36; height: width; radius: 12
            color: "#2c2c2e"; clip: true
            Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(128, 128) }
            Glyph { anchors.centerIn: parent; text: card.isPlexamp ? "album" : "music_note"; size: 24; color: card.isPlexamp ? card.plexTint : "#8e8e93"; visible: !card.player?.trackArtUrl }
        }
        IconButton {
            anchors.horizontalCenter: parent.horizontalCenter; anchors.bottom: parent.bottom
            icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 30; iconSize: 22; enabled: !!card.player
            onClicked: { card.service.playPause(); card.shelf.interacted(); }
        }
    }

    // ---- Wide (4x1): true 2-column deck (large art left | metadata + transport + inline output selector right)
    Item {
        anchors.fill: parent
        visible: card.wide

        // Left column: large album art + player switcher badge
        Item {
            id: wideLeft
            width: 146; height: parent.height
            Rectangle {
                id: wideArt
                width: 126; height: 126; radius: 14
                anchors.horizontalCenter: parent.horizontalCenter
                y: 0
                color: "#2c2c2e"; clip: true
                Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(256, 256) }
                Glyph { anchors.centerIn: parent; text: card.isPlexamp ? "album" : "music_note"; size: 42; color: card.isPlexamp ? card.plexTint : "#8e8e93"; visible: !card.player?.trackArtUrl }
            }
            Rectangle {
                anchors.top: wideArt.bottom; anchors.topMargin: 8; anchors.horizontalCenter: parent.horizontalCenter
                height: 20; width: Math.min(parent.width, widePl.implicitWidth + 16); radius: 10
                color: "#242426"
                visible: card.players.length > 0
                IslandText { id: widePl; anchors.centerIn: parent; width: Math.min(implicitWidth, parent.width - 12); text: (card.player?.identity || "Player") + (card.players.length > 1 ? " ⇄" : ""); font.pixelSize: 10; color: card.isPlexamp ? card.plexTint : "#d1d1d6" }
                MouseArea {
                    anchors.fill: parent; enabled: card.players.length > 1; cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: {
                        const i = card.players.indexOf(card.player);
                        card.service.selectedPlayer = card.players[(i + 1) % card.players.length].dbusName;
                        card.shelf.interacted();
                    }
                }
            }
        }

        // Right column: metadata + progress + transport + inline output list
        Item {
            anchors.left: wideLeft.right; anchors.leftMargin: 16
            anchors.right: parent.right
            height: parent.height

            // Metadata & transport section (left side of right pane)
            Item {
                id: wideMain
                anchors.left: parent.left
                anchors.right: wideOutputs.left; anchors.rightMargin: 14
                height: parent.height

                Column {
                    id: wideMeta
                    width: parent.width - wideWave.width - 8
                    spacing: 2
                    IslandText { width: parent.width; text: card.player?.trackTitle || card.info.track?.title || "Nothing playing"; font.pixelSize: 15; font.weight: Font.DemiBold }
                    IslandText { width: parent.width; text: card.player ? (card.player.trackArtist || card.player.identity) : "Start music in any MPRIS player"; font.pixelSize: 12; color: "#d1d1d6" }
                    IslandText {
                        width: parent.width; secondary: true; font.pixelSize: 11
                        text: (card.player?.trackAlbum || card.info.track?.album || "") + (card.info.track?.year ? " · " + card.info.track.year : "")
                        visible: text !== ""
                    }
                }
                Waveform {
                    id: wideWave
                    anchors.right: parent.right; y: 4
                    playing: !!card.player && card.player.isPlaying
                    maxHeight: 16; color: card.isPlexamp ? card.plexTint : "#c89bff"
                }

                Item {
                    id: wideProgress
                    anchors.top: wideMeta.bottom; anchors.topMargin: 14
                    width: parent.width; height: 14
                    IslandText { id: wel; anchors.left: parent.left; anchors.verticalCenter: parent.verticalCenter; text: card.stamp(card.position); font.pixelSize: 10; secondary: true; font.features: ({"tnum": 1}) }
                    IslandText { id: wrem; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; text: card.length > 0 ? "-" + card.stamp(card.length - card.position) : "--:--"; font.pixelSize: 10; secondary: true; font.features: ({"tnum": 1}) }
                    Rectangle {
                        id: wtrack
                        anchors.left: wel.right; anchors.leftMargin: 8; anchors.right: wrem.left; anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        height: 4; radius: 2; color: "#3a3a3c"
                        Rectangle { height: parent.height; radius: 2; color: card.barTint; width: card.length > 0 ? parent.width * Math.min(1, card.position / card.length) : 0; Behavior on width { NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } } }
                        MouseArea {
                            anchors.fill: parent; anchors.margins: -6
                            enabled: !!card.player && card.player.canSeek && card.length > 0
                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: mouse => { card.player.position = Math.max(0, Math.min(1, (mouse.x - 6) / wtrack.width)) * card.length; card.sync(); card.shelf.interacted(); }
                        }
                    }
                }

                Row {
                    anchors.bottom: parent.bottom; anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 6
                    IconButton { icon: "shuffle"; size: 30; iconSize: 17; enabled: !!card.player && card.player.shuffleSupported; active: !!card.player && card.player.shuffle; tint: "#d1d1d6"; activeTint: card.isPlexamp ? card.plexTint : Commons.Color.accent
                                 onClicked: { card.player.shuffle = !card.player.shuffle; card.shelf.interacted(); } }
                    IconButton {
                        visible: card.isPlexamp
                        icon: "favorite"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: "#ff375f"
                        filled: card.info.liked === true; active: card.info.liked === true
                        enabled: card.ratingMatches
                        Accessible.name: card.info.liked ? "Unlove track" : "Love track"
                        onClicked: card.shelf.act("plexamp.like", {liked: card.info.liked !== true, ratingKey: card.info.track.ratingKey, serverId: card.info.serverId})
                    }
                    IconButton { icon: "skip_previous"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoPrevious; onClicked: { card.service.previous(); card.shelf.interacted(); } }
                    IconButton { icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 38; iconSize: 32; enabled: !!card.player; onClicked: { card.service.playPause(); card.shelf.interacted(); } }
                    IconButton { icon: "skip_next"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoNext; onClicked: { card.service.next(); card.shelf.interacted(); } }
                    IconButton {
                        icon: card.player && card.player.loopState === MprisLoopState.Track ? "repeat_one" : "repeat"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: card.isPlexamp ? card.plexTint : Commons.Color.accent
                        enabled: !!card.player && card.player.loopSupported; active: !!card.player && card.player.loopState !== MprisLoopState.None
                        onClicked: {
                            const s = card.player.loopState;
                            card.player.loopState = s === MprisLoopState.None ? MprisLoopState.Playlist : (s === MprisLoopState.Playlist ? MprisLoopState.Track : MprisLoopState.None);
                            card.shelf.interacted();
                        }
                    }
                    IconButton {
                        visible: card.isPlexamp
                        icon: "radio"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: card.plexTint; active: card.picking
                        enabled: ((card.info.stations || []).length + (card.info.playlists || []).length) > 0
                        Accessible.name: "Stations and playlists"
                        onClicked: { card.picking = !card.picking; card.shelf.interacted(); }
                    }
                }
            }

            // Inline PipeWire output selector (right column of Wide deck)
            Rectangle {
                id: wideOutputs
                anchors.right: parent.right
                width: 176; height: parent.height
                radius: 12; color: "#18181a"; border.color: "#242426"
                Column {
                    anchors.fill: parent; anchors.margins: 8; spacing: 3
                    IslandText { text: "OUTPUT"; font.pixelSize: 9; font.weight: Font.DemiBold; secondary: true }
                    Flickable {
                        width: parent.width; height: parent.height - 18
                        contentHeight: wSinkCol.implicitHeight; clip: true
                        boundsBehavior: Flickable.StopAtBounds
                        Column {
                            id: wSinkCol; width: parent.width; spacing: 2
                            Repeater {
                                model: card.sinks
                                Rectangle {
                                    required property var modelData
                                    width: wSinkCol.width; height: 24; radius: 7
                                    readonly property bool current: Pipewire.defaultAudioSink === modelData
                                    color: wSinkMouse.containsMouse ? "#2c2c2e" : (current ? "#222226" : "transparent")
                                    Row {
                                        anchors.fill: parent; anchors.leftMargin: 6; spacing: 5
                                        Glyph { text: parent.parent.current ? "check" : "speaker"; size: 13; color: parent.parent.current ? "#30d158" : "#8e8e93"; anchors.verticalCenter: parent.verticalCenter }
                                        IslandText { text: card.sinkLabel(modelData); width: parent.width - 26; font.pixelSize: 10; anchors.verticalCenter: parent.verticalCenter }
                                    }
                                    MouseArea {
                                        id: wSinkMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                        onClicked: { Pipewire.preferredDefaultAudioSink = modelData; card.shelf.interacted(); }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ---- Medium (2x1): classic compact deck with optional Plexamp ♡ & Stations
    Item {
        anchors.fill: parent
        visible: !card.small && !card.wide

        Rectangle {
            id: art
            width: 62; height: 62; radius: 12
            color: "#2c2c2e"; clip: true
            Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(128, 128) }
            Glyph { anchors.centerIn: parent; text: card.isPlexamp ? "album" : "music_note"; size: 28; color: card.isPlexamp ? card.plexTint : "#8e8e93"; visible: !card.player?.trackArtUrl }
        }
        Column {
            anchors.left: art.right; anchors.leftMargin: 12
            anchors.right: topRight.left; anchors.rightMargin: 8
            anchors.verticalCenter: art.verticalCenter
            spacing: 2
            IslandText { width: parent.width; text: card.player?.trackTitle || card.info.track?.title || "Nothing playing"; font.pixelSize: 14; font.weight: Font.DemiBold }
            IslandText { width: parent.width; secondary: true; text: card.player ? (card.player.trackArtist || card.player.identity) : "Start music in any MPRIS player" }
            Rectangle {
                visible: card.players.length > 1
                height: 18; width: pl.implicitWidth + 16; radius: 9; color: "#2c2c2e"
                IslandText { id: pl; anchors.centerIn: parent; text: (card.player?.identity || "Player") + "  ⇄"; font.pixelSize: 10; color: card.isPlexamp ? card.plexTint : "#d1d1d6" }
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
        Row {
            id: topRight
            anchors.right: parent.right; anchors.top: art.top; anchors.topMargin: 2
            spacing: 4
            Waveform { anchors.verticalCenter: parent.verticalCenter; playing: !!card.player && card.player.isPlaying; maxHeight: 16; color: card.isPlexamp ? card.plexTint : "#c89bff" }
            IconButton { visible: card.isPlexamp; icon: "open_in_new"; size: 24; iconSize: 14; tint: Commons.Color.muted; Accessible.name: "Open Plexamp"; onClicked: card.shelf.act("plexamp.open") }
        }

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
                Rectangle { height: parent.height; radius: 2; color: card.barTint; width: card.length > 0 ? parent.width * Math.min(1, card.position / card.length) : 0; Behavior on width { NumberAnimation { duration: Style.duration(220); easing.type: Easing.OutCubic } } }
                MouseArea {
                    anchors.fill: parent; anchors.margins: -6
                    enabled: !!card.player && card.player.canSeek && card.length > 0
                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                    onClicked: mouse => { card.player.position = Math.max(0, Math.min(1, (mouse.x - 6) / track.width)) * card.length; card.sync(); card.shelf.interacted(); }
                }
            }
        }

        Row {
            anchors.top: progress.bottom; anchors.topMargin: 6
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: card.isPlexamp ? 4 : 8
            IconButton { icon: "shuffle"; size: 28; iconSize: 16; enabled: !!card.player && card.player.shuffleSupported; active: !!card.player && card.player.shuffle; tint: "#d1d1d6"; activeTint: card.isPlexamp ? card.plexTint : Commons.Color.accent
                         onClicked: { card.player.shuffle = !card.player.shuffle; card.shelf.interacted(); } }
            IconButton {
                visible: card.isPlexamp
                icon: "favorite"; size: 28; iconSize: 16; tint: "#d1d1d6"; activeTint: "#ff375f"
                filled: card.info.liked === true; active: card.info.liked === true
                enabled: card.ratingMatches
                Accessible.name: card.info.liked ? "Unlove track" : "Love track"
                onClicked: card.shelf.act("plexamp.like", {liked: card.info.liked !== true, ratingKey: card.info.track.ratingKey, serverId: card.info.serverId})
            }
            IconButton { icon: "skip_previous"; size: 32; iconSize: 24; enabled: !!card.player && card.player.canGoPrevious; onClicked: { card.service.previous(); card.shelf.interacted(); } }
            IconButton { icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 36; iconSize: 30; enabled: !!card.player; onClicked: { card.service.playPause(); card.shelf.interacted(); } }
            IconButton { icon: "skip_next"; size: 32; iconSize: 24; enabled: !!card.player && card.player.canGoNext; onClicked: { card.service.next(); card.shelf.interacted(); } }
            IconButton {
                icon: card.player && card.player.loopState === MprisLoopState.Track ? "repeat_one" : "repeat"; size: 28; iconSize: 16; tint: "#d1d1d6"; activeTint: card.isPlexamp ? card.plexTint : Commons.Color.accent
                enabled: !!card.player && card.player.loopSupported; active: !!card.player && card.player.loopState !== MprisLoopState.None
                onClicked: {
                    const s = card.player.loopState;
                    card.player.loopState = s === MprisLoopState.None ? MprisLoopState.Playlist : (s === MprisLoopState.Playlist ? MprisLoopState.Track : MprisLoopState.None);
                    card.shelf.interacted();
                }
            }
            IconButton {
                visible: card.isPlexamp
                icon: "radio"; size: 28; iconSize: 16; tint: "#d1d1d6"; activeTint: card.plexTint; active: card.picking
                enabled: ((card.info.stations || []).length + (card.info.playlists || []).length) > 0
                Accessible.name: "Stations and playlists"
                onClicked: { card.picking = !card.picking; card.outputs = false; card.shelf.interacted(); }
            }
            IconButton {
                icon: "speaker"; size: 28; iconSize: 16; tint: "#d1d1d6"; active: card.outputs; enabled: card.sinks.length > 0
                Accessible.name: "Audio output"
                onClicked: { card.outputs = !card.outputs; card.picking = false; card.shelf.interacted(); }
            }
        }

        // Output device picker overlay (Medium size)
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

    // Plexamp Stations & Playlists drawer (works in both Medium and Wide sizes)
    Rectangle {
        visible: card.picking && !card.small
        anchors.fill: parent
        z: 10
        radius: 12; color: "#1c1c1e"; border.color: "#2c2c2e"
        Item {
            id: pickHead
            x: 8; y: 6; width: parent.width - 16; height: 24
            IslandText { anchors.verticalCenter: parent.verticalCenter; text: "Stations & playlists"; font.pixelSize: 11; font.weight: Font.DemiBold; secondary: true }
            IconButton { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; icon: "close"; size: 22; iconSize: 14; onClicked: card.picking = false }
        }
        Flickable {
            id: pickFlick
            x: 6; y: 32; width: parent.width - 12; height: parent.height - 38
            contentHeight: pickCol.implicitHeight; clip: true
            boundsBehavior: Flickable.StopAtBounds
            C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
            Column {
                id: pickCol
                width: pickFlick.width - 6
                Repeater {
                    model: (card.info.stations || []).concat(card.info.playlists || [])
                    Rectangle {
                        required property var modelData
                        width: pickCol.width; height: 26; radius: 8
                        color: pickMouse.containsMouse ? "#2c2c2e" : "transparent"
                        Glyph { id: pickIcon; x: 6; anchors.verticalCenter: parent.verticalCenter; text: modelData.icon || "radio"; size: 15; color: modelData.kind === "station" ? card.plexTint : "#8e8e93" }
                        IslandText { anchors.left: pickIcon.right; anchors.leftMargin: 8; anchors.right: cnt.left; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                                     text: modelData.title; font.pixelSize: 11 }
                        IslandText { id: cnt; anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                                     text: modelData.count ? modelData.count + " tracks" : (modelData.kind === "station" ? "radio" : ""); font.pixelSize: 10; secondary: true }
                        MouseArea { id: pickMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                    onClicked: { card.shelf.act("plexamp.play", {kind: modelData.kind, key: modelData.key}); card.picking = false; } }
                    }
                }
            }
        }
    }
}
