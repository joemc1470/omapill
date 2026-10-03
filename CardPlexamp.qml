import QtQuick
import QtQuick.Controls as C
import Quickshell.Services.Mpris

// Plexamp: always targets Plexamp's own MPRIS player (even if a browser is playing too),
// plus the extras only Plexamp/Plex can do: ♡ rating, stations and playlists (bridge).
Card {
    id: card
    property var shelf: null
    readonly property var service: shelf ? shelf.service : null
    readonly property var player: service ? service.plexampPlayer : null
    readonly property var info: shelf?.snapshot?.plexamp || ({available: false})
    readonly property bool ratingMatches: info.available === true && !info.error && !!info.serverId && !!info.track?.ratingKey && !!player
        && player.trackTitle === info.track.title && player.trackArtist === info.track.artist && player.trackAlbum === info.track.album
    readonly property real length: player && player.lengthSupported ? player.length : 0
    property real position: 0
    property bool picking: false
    readonly property color plex: "#e5a00d"
    function stamp(s) { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }
    function sync() { position = player && player.positionSupported ? player.position : 0; }
    onPlayerChanged: sync()
    Timer {
        interval: 1000; repeat: true; triggeredOnStart: true
        running: card.visible && !!card.player
        onTriggered: { if (card.player) card.player.positionChanged(); card.sync(); }
    }

    Item {
        anchors.fill: parent

        // Not running
        Column {
            visible: !card.player
            anchors.centerIn: parent
            spacing: 10
            Glyph { anchors.horizontalCenter: parent.horizontalCenter; text: "album"; size: 34; color: card.plex }
            IslandText { anchors.horizontalCenter: parent.horizontalCenter; text: "Plexamp isn't running"; secondary: true }
            PillButton { anchors.horizontalCenter: parent.horizontalCenter; text: "Open Plexamp"; onClicked: card.shelf.act("plexamp.open") }
        }

        Item {
            anchors.fill: parent
            visible: !!card.player
            Rectangle {
                id: art
                width: 62; height: 62; radius: 12; color: "#2c2c2e"; clip: true
                Image { anchors.fill: parent; source: card.player?.trackArtUrl || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(128, 128) }
                Glyph { anchors.centerIn: parent; text: "album"; size: 28; color: "#8e8e93"; visible: !card.player?.trackArtUrl }
            }
            Column {
                anchors.left: art.right; anchors.leftMargin: 12
                anchors.right: topRight.left; anchors.rightMargin: 6
                anchors.verticalCenter: art.verticalCenter
                spacing: 1
                IslandText { width: parent.width; text: card.player?.trackTitle || card.info.track?.title || "Nothing queued"; font.pixelSize: 14; font.weight: Font.DemiBold }
                IslandText { width: parent.width; text: card.player?.trackArtist || card.info.track?.artist || ""; color: "#d1d1d6" }
                IslandText { width: parent.width; secondary: true; font.pixelSize: 11
                             text: (card.player?.trackAlbum || card.info.track?.album || "") + (card.info.track?.year ? " · " + card.info.track.year : "") }
            }
            Row {
                id: topRight
                anchors.right: parent.right; anchors.top: art.top
                spacing: 0
                Waveform { anchors.verticalCenter: parent.verticalCenter; playing: !!card.player && card.player.isPlaying; maxHeight: 14; color: card.plex }
                Item { width: 6; height: 1 }
                IconButton { icon: "open_in_new"; size: 26; iconSize: 15; tint: "#8e8e93"; Accessible.name: "Open Plexamp"; onClicked: card.shelf.act("plexamp.open") }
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
                    Rectangle { height: parent.height; radius: 2; color: card.plex; width: card.length > 0 ? parent.width * Math.min(1, card.position / card.length) : 0; Behavior on width { NumberAnimation { duration: 250 } } }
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
                spacing: 6
                IconButton { icon: "shuffle"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: card.plex
                             enabled: !!card.player && card.player.shuffleSupported; active: !!card.player && card.player.shuffle
                             onClicked: { card.player.shuffle = !card.player.shuffle; card.shelf.interacted(); } }
                IconButton { icon: "favorite"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: "#ff375f"
                             filled: card.info.liked === true; active: card.info.liked === true
                             enabled: card.ratingMatches
                             Accessible.name: card.info.liked ? "Unlove track" : "Love track"
                             onClicked: card.shelf.act("plexamp.like", {liked: card.info.liked !== true, ratingKey: card.info.track.ratingKey, serverId: card.info.serverId}) }
                IconButton { icon: "skip_previous"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoPrevious; onClicked: { card.player.previous(); card.shelf.interacted(); } }
                IconButton { icon: card.player?.isPlaying ? "pause" : "play_arrow"; size: 38; iconSize: 32; enabled: !!card.player && card.player.canTogglePlaying
                             onClicked: { card.player.togglePlaying(); card.shelf.interacted(); } }
                IconButton { icon: "skip_next"; size: 34; iconSize: 26; enabled: !!card.player && card.player.canGoNext; onClicked: { card.player.next(); card.shelf.interacted(); } }
                IconButton { icon: card.player && card.player.loopState === MprisLoopState.Track ? "repeat_one" : "repeat"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: card.plex
                             enabled: !!card.player && card.player.loopSupported; active: !!card.player && card.player.loopState !== MprisLoopState.None
                             onClicked: {
                                 const s = card.player.loopState;
                                 card.player.loopState = s === MprisLoopState.None ? MprisLoopState.Playlist : (s === MprisLoopState.Playlist ? MprisLoopState.Track : MprisLoopState.None);
                                 card.shelf.interacted();
                             } }
                IconButton { icon: "radio"; size: 30; iconSize: 17; tint: "#d1d1d6"; activeTint: card.plex; active: card.picking
                             enabled: ((card.info.stations || []).length + (card.info.playlists || []).length) > 0
                             Accessible.name: "Stations and playlists"
                             onClicked: { card.picking = !card.picking; card.shelf.interacted(); } }
            }
        }

        // Stations + playlists picker
        Rectangle {
            visible: card.picking && !!card.player
            anchors.fill: parent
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
                            Glyph { id: pickIcon; x: 6; anchors.verticalCenter: parent.verticalCenter; text: modelData.icon || "radio"; size: 15; color: modelData.kind === "station" ? card.plex : "#8e8e93" }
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
}
