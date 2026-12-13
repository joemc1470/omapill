import QtQuick
import QtQuick.Controls as C
import Quickshell.Services.Pipewire
import qs.Commons as Commons

// Focused hardware controls: live PipeWire volume (zero subprocess forks) & throttled brightness sliders,
// battery & AirPods glance, and quick screenshot. All settings live in SettingsPopover.qml.
Card {
    id: card
    title: card.small ? "" : "Controls"
    icon: "tune"
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property var sys: snapshot.system || ({})

    PwObjectTracker { objects: Pipewire.defaultAudioSink ? [Pipewire.defaultAudioSink] : [] }
    readonly property var sinkAudio: Pipewire.defaultAudioSink?.audio ?? null
    readonly property bool volumeAvailable: !!sinkAudio || !!card.sys.volume
    readonly property bool volumeMuted: sinkAudio ? !!sinkAudio.muted : !!(card.sys.volume?.muted)
    readonly property int volumePercent: sinkAudio
        ? Math.round((sinkAudio.volume || 0) * 100)
        : Math.round(card.sys.volume?.percent || 0)

    property int pendingVolume: -1
    property int pendingBrightness: -1

    function percent(v) { return v === null || v === undefined ? "—" : Math.round(v) + "%"; }
    function toggleMute() {
        if (sinkAudio) {
            sinkAudio.muted = !sinkAudio.muted;
        } else if (card.shelf) {
            card.shelf.act("audio.mute");
        }
    }
    function queueVolume(v) {
        const clamped = Math.max(0, Math.min(100, Math.round(v)));
        if (sinkAudio) {
            sinkAudio.muted = false;
            sinkAudio.volume = clamped / 100.0;
            return;
        }
        pendingVolume = clamped;
        if (!volThrottle.running) volThrottle.start();
    }
    function commitVolume(v) {
        volThrottle.stop();
        pendingVolume = -1;
        const clamped = Math.max(0, Math.min(100, Math.round(v)));
        if (sinkAudio) {
            sinkAudio.muted = false;
            sinkAudio.volume = clamped / 100.0;
            return;
        }
        if (card.shelf) card.shelf.act("audio.set", {value: clamped});
    }
    function queueBrightness(v) {
        pendingBrightness = Math.max(1, Math.min(100, Math.round(v)));
        if (!brightThrottle.running) brightThrottle.start();
    }
    function commitBrightness(v) {
        brightThrottle.stop();
        pendingBrightness = -1;
        card.shelf.act("brightness.set", {value: Math.max(1, Math.min(100, Math.round(v)))});
    }

    Timer {
        id: volThrottle
        interval: 50; repeat: false
        onTriggered: {
            if (card.pendingVolume >= 0) {
                const v = card.pendingVolume;
                card.pendingVolume = -1;
                card.shelf.act("audio.set", {value: v});
            }
        }
    }
    Timer {
        id: brightThrottle
        interval: 50; repeat: false
        onTriggered: {
            if (card.pendingBrightness >= 0) {
                const v = card.pendingBrightness;
                card.pendingBrightness = -1;
                card.shelf.act("brightness.set", {value: v});
            }
        }
    }

    extras: [
        IconButton {
            icon: "screenshot_region"; size: 26; iconSize: 16; visible: !card.small
            Accessible.name: "Screenshot region"
            onClicked: { card.shelf.closeRequested(); card.shelf.act("screenshot", {mode: "region"}); }
        }
    ]

    // Small (1x1): volume & brightness sliders stacked cleanly.
    Column {
        anchors.fill: parent
        anchors.topMargin: 4
        visible: card.small
        spacing: 12
        Row {
            width: parent.width; spacing: 4
            IconButton {
                icon: card.volumeMuted ? "volume_off" : "volume_up"; size: 22; iconSize: 14
                enabled: card.volumeAvailable; Accessible.name: card.volumeMuted ? "Unmute" : "Mute"
                onClicked: card.toggleMute()
            }
            IslandSlider {
                width: parent.width - 26; from: 0; to: 100
                value: card.volumePercent; enabled: card.volumeAvailable
                onMoved: card.queueVolume(value)
                onPressedChanged: if (!pressed) card.commitVolume(value)
            }
        }
        Row {
            width: parent.width; spacing: 4
            Glyph { width: 22; height: 22; text: "light_mode"; size: 14; color: "#d1d1d6" }
            IslandSlider {
                width: parent.width - 26; from: 1; to: 100
                value: card.sys.brightness || 1; enabled: card.sys.brightness !== null && card.sys.brightness !== undefined
                onMoved: card.queueBrightness(value)
                onPressedChanged: if (!pressed) card.commitBrightness(value)
            }
        }
        Row {
            visible: !!card.sys.battery
            spacing: 5
            Glyph {
                text: card.sys.battery && /charg/i.test(card.sys.battery.status) && !/dis/i.test(card.sys.battery.status) ? "battery_charging_full" : "battery_5_bar"
                size: 14; color: "#30d158"; anchors.verticalCenter: parent.verticalCenter
            }
            IslandText { text: card.percent(card.sys.battery?.percent); font.pixelSize: 11; font.features: ({"tnum": 1}); anchors.verticalCenter: parent.verticalCenter }
        }
    }

    // Medium (2x1): sliders + live percent + battery + AirPods.
    Column {
        visible: !card.small
        anchors.fill: parent
        spacing: 8
        Row {
            width: parent.width; spacing: 4
            IconButton {
                icon: card.volumeMuted ? "volume_off" : "volume_up"; size: 26; iconSize: 16
                enabled: card.volumeAvailable; Accessible.name: card.volumeMuted ? "Unmute" : "Mute"
                onClicked: card.toggleMute()
            }
            IslandSlider {
                id: medVol
                width: parent.width - 26 - 40 - 8; from: 0; to: 100
                value: card.volumePercent; enabled: card.volumeAvailable
                onMoved: card.queueVolume(value)
                onPressedChanged: if (!pressed) card.commitVolume(value)
            }
            IslandText {
                width: 40; height: 26
                text: medVol.pressed ? Math.round(medVol.value) + "%" : (card.volumeAvailable ? card.percent(card.volumePercent) : "—")
                font.pixelSize: 10; horizontalAlignment: Text.AlignRight; font.features: ({"tnum": 1})
            }
        }
        Row {
            width: parent.width; spacing: 4
            Glyph { width: 26; height: 26; text: "light_mode"; size: 16; color: "#d1d1d6" }
            IslandSlider {
                id: medBright
                width: parent.width - 26 - 40 - 8; from: 1; to: 100
                value: card.sys.brightness || 1; enabled: card.sys.brightness !== null && card.sys.brightness !== undefined
                onMoved: card.queueBrightness(value)
                onPressedChanged: if (!pressed) card.commitBrightness(value)
            }
            IslandText {
                width: 40; height: 26
                text: medBright.pressed ? Math.round(medBright.value) + "%" : card.percent(card.sys.brightness)
                font.pixelSize: 10; horizontalAlignment: Text.AlignRight; font.features: ({"tnum": 1})
            }
        }
        Row {
            spacing: 6; height: 22
            Glyph {
                text: card.sys.battery ? (/charg/i.test(card.sys.battery.status) && !/dis/i.test(card.sys.battery.status) ? "battery_charging_full" : "battery_5_bar") : "power"
                size: 15; color: "#30d158"; anchors.verticalCenter: parent.verticalCenter
            }
            IslandText {
                anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 11
                text: card.sys.battery
                    ? card.percent(card.sys.battery.percent) + " · " + card.sys.battery.status + (card.sys.battery.minutes ? " · about " + Math.round(card.sys.battery.minutes / 60 * 10) / 10 + "h left" : "")
                    : "Desktop AC power"
            }
        }
        Row {
            visible: !!card.snapshot.pods; spacing: 6; height: 22
            Glyph { text: "earbuds"; size: 15; color: "#d1d1d6"; anchors.verticalCenter: parent.verticalCenter }
            IslandText {
                anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 11
                text: (card.snapshot.pods?.name || "AirPods") + "  " + (card.snapshot.pods?.levels || []).map(l => l.name + " " + l.level + "%" + (l.charging ? "⚡" : "")).join(" · ")
            }
        }
    }
}
