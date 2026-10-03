import QtQuick

// The compact Dynamic Island. Date · time · weather always sit in the middle;
// live activities take a side instead of replacing them.
//   left : approvals (red count) > new iMessage > album art (music)
//   right: volume/brightness OSD > calendar event > focus timer > waveform (music)
// The calendar event follows OmaCal's bar: named from its earliest reminder (or
// alertLeadMinutes) until it ends — "Title · in 12m", then "· until 2:30pm", "+N" for overlaps.
Item {
    id: root
    property var service: null
    property double now: Date.now() / 1000
    property bool micMuted: false
    readonly property var snapshot: service ? service.snapshot : ({})
    readonly property var player: service ? service.activityPlayer : null
    readonly property int approvals: (snapshot.approvals || []).length
    readonly property bool osd: !!snapshot.osd && snapshot.osd.until > now
    readonly property var calBar: snapshot.calendarBar || null
    readonly property bool meetingSoon: !!calBar
    // rank 1 about to start · 2 under way · 3 coming (reminder window) · 4 all-day
    readonly property color calTint: !calBar ? "#f5f5f7" : (calBar.rank === 1 ? "#ff9f0a" : (calBar.rank === 2 ? "#30d158" : "#d1d1d6"))
    readonly property bool playing: !!player && player.isPlaying
    readonly property bool focusOn: !!service && (service.focusRunning || service.focusStarted)
    readonly property var message: (snapshot.messages || []).find(m => m.at && now - m.at < 90) || null
    readonly property bool welcome: false   // the "hello" live activity replaces the old text greeting
    readonly property var weather: snapshot.weather || null

    readonly property string leftKind: approvals ? "approvals" : (message ? "message" : (playing ? "art" : ""))
    readonly property string rightKind: osd ? "osd" : (meetingSoon ? "meeting" : (focusOn ? "focus" : (playing ? "wave" : (!snapshot.connected ? "connecting" : ""))))
    readonly property int preferredWidth: Math.round(center.implicitWidth + (leftSlot.width ? leftSlot.width + 10 : 0) + (rightSlot.width ? rightSlot.width + 10 : 0) + 32)

    function clock(s) { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }
    function weatherIcon(code, day) {
        if (code === 0) return day ? "sunny" : "clear_night";
        if (code <= 2) return day ? "partly_cloudy_day" : "partly_cloudy_night";
        if (code === 3) return "cloud";
        if (code === 45 || code === 48) return "foggy";
        if ((code >= 71 && code <= 77) || code === 85 || code === 86) return "weather_snowy";
        if (code >= 95) return "thunderstorm";
        return "rainy";
    }
    function weatherTint(code, day) { return code <= 1 ? (day ? "#ffd60a" : "#bfd4ff") : (code >= 51 ? "#64d2ff" : "#d1d1d6"); }
    readonly property string dateText: Qt.formatDateTime(new Date(now * 1000), "ddd MMM d")
    readonly property string timeText: Qt.formatDateTime(new Date(now * 1000), "h:mm AP")
    // Spoken/accessible summary of what the island shows.
    readonly property string headline: {
        const parts = [];
        if (micMuted) parts.push("Microphone muted");
        if (approvals) parts.push(approvals + " approval" + (approvals === 1 ? "" : "s") + " waiting");
        if (message) parts.push("Message from " + message.name);
        if (osd) parts.push(snapshot.osd.label + " " + snapshot.osd.value + "%");
        if (meetingSoon) parts.push((calBar.items || [calBar.label]).join(", "));
        if (focusOn) parts.push((service.focusMode === "focus" ? "Focus " : "Break ") + clock(service.focusLeft));
        if (playing) parts.push((player.trackTitle || player.identity) + " playing");
        parts.push(dateText + " " + timeText + (weather ? " " + weather.temp + "°" : ""));
        return parts.join(" · ");
    }

    // ---- left slot
    Item {
        id: leftSlot
        x: 12; anchors.verticalCenter: parent.verticalCenter
        height: parent.height
        width: root.leftKind === "approvals" ? approvalsRow.implicitWidth : (root.leftKind ? 20 : 0)
        Row {
            id: approvalsRow
            visible: root.leftKind === "approvals"
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            Rectangle {
                width: 8; height: 8; radius: 4; color: "#ff453a"; anchors.verticalCenter: parent.verticalCenter
                SequentialAnimation on opacity { running: root.leftKind === "approvals"; loops: Animation.Infinite; NumberAnimation { to: 0.3; duration: 600 } NumberAnimation { to: 1; duration: 600 } }
            }
            IslandText { text: root.approvals; color: "#ff6961"; font.pixelSize: 12; font.weight: Font.Bold; anchors.verticalCenter: parent.verticalCenter }
        }
        Rectangle {
            visible: root.leftKind === "art" || root.leftKind === "message"
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(20, parent.height - 4); height: width; radius: root.leftKind === "message" ? 10 : 5
            color: root.leftKind === "message" ? "#30d158" : "#2c2c2e"; clip: true
            Image {
                id: leftImage
                anchors.fill: parent
                source: root.leftKind === "art" ? (root.player?.trackArtUrl || "") : (root.leftKind === "message" ? (root.message?.avatar || "") : "")
                fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(48, 48)
                visible: status === Image.Ready
            }
            Glyph { anchors.centerIn: parent; visible: !leftImage.visible; text: root.leftKind === "message" ? "chat_bubble" : "music_note"; size: 12; color: root.leftKind === "message" ? "#000000" : "#d1d1d6" }
        }
    }

    // ---- centre: date · time · weather (always visible)
    Row {
        id: center
        anchors.verticalCenter: parent.verticalCenter
        x: Math.round(leftSlot.x + (leftSlot.width ? leftSlot.width + 10 : 0) + ((rightSlot.x - (rightSlot.width ? 10 : 0)) - (leftSlot.x + (leftSlot.width ? leftSlot.width + 10 : 0)) - implicitWidth) / 2)
        spacing: 6
        Glyph {   // persistent while the microphone is muted
            visible: root.micMuted
            anchors.verticalCenter: parent.verticalCenter
            text: "mic_off"; size: 13; color: "#ff453a"
            Accessible.name: "Microphone muted"
        }
        IslandText {
            anchors.verticalCenter: parent.verticalCenter
            text: root.welcome ? "Welcome back" : root.dateText + "  ·  " + root.timeText
            font.pixelSize: 11; font.weight: Font.Medium; font.features: ({"tnum": 1})
            color: "#f5f5f7"
        }
        IslandText { visible: !!root.weather && !root.welcome; anchors.verticalCenter: parent.verticalCenter; text: "·"; font.pixelSize: 11; color: "#8e8e93" }
        IslandText {
            visible: !!root.weather && !root.welcome
            anchors.verticalCenter: parent.verticalCenter
            text: root.weather ? root.weather.temp + "°" : ""
            font.pixelSize: 11; font.weight: Font.Medium
        }
        Glyph {
            visible: !!root.weather && !root.welcome
            anchors.verticalCenter: parent.verticalCenter
            text: root.weather ? root.weatherIcon(root.weather.code, root.weather.day) : ""
            size: 14
            color: root.weather ? root.weatherTint(root.weather.code, root.weather.day) : "#d1d1d6"
        }
    }

    // ---- right slot
    Item {
        id: rightSlot
        anchors.right: parent.right; anchors.rightMargin: 12
        anchors.verticalCenter: parent.verticalCenter
        height: parent.height
        width: root.rightKind === "wave" ? 22 : (root.rightKind === "connecting" ? 16 : (root.rightKind ? rightRow.implicitWidth : 0))
        Waveform { visible: root.rightKind === "wave"; anchors.centerIn: parent; playing: root.playing; maxHeight: 14; bars: 5; barWidth: 2.4 }
        Glyph { visible: root.rightKind === "connecting"; anchors.centerIn: parent; text: "sync"; size: 14; color: "#8e8e93" }
        Row {
            id: rightRow
            visible: root.rightKind === "osd" || root.rightKind === "meeting" || root.rightKind === "focus"
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            Glyph {
                anchors.verticalCenter: parent.verticalCenter
                size: 14
                text: root.rightKind === "osd" ? (/bright/i.test(root.snapshot.osd?.label || "") ? "light_mode" : (/volume/i.test(root.snapshot.osd?.label || "") ? "volume_up" : "battery_charging_full"))
                      : root.rightKind === "meeting" ? "event" : (root.service?.focusMode === "break" ? "coffee" : "timer")
                color: root.rightKind === "meeting" ? root.calTint : ((root.rightKind === "focus" && root.service?.focusMode !== "break") ? "#ff9f0a" : (root.rightKind === "focus" ? "#30d158" : "#f5f5f7"))
            }
            Rectangle {
                visible: root.rightKind === "osd"
                anchors.verticalCenter: parent.verticalCenter
                width: 46; height: 4; radius: 2; color: "#3a3a3c"
                Rectangle { width: parent.width * Math.max(0, Math.min(100, root.snapshot.osd?.value || 0)) / 100; height: parent.height; radius: 2; color: "#f5f5f7"; Behavior on width { NumberAnimation { duration: 140 } } }
            }
            IslandText {
                visible: root.rightKind !== "osd"
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, 250)
                font.pixelSize: 11; font.weight: Font.DemiBold; font.features: ({"tnum": 1})
                color: root.rightKind === "meeting" ? root.calTint : (root.service?.focusMode === "break" ? "#30d158" : "#ff9f0a")
                text: root.rightKind === "meeting" ? (root.calBar ? root.calBar.label : "")
                      : (root.service ? root.clock(root.service.focusLeft) : "")
            }
        }
    }
}
