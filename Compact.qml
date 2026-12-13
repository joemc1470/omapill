import QtQuick
import qs.Commons
import qs.Commons as Commons

// Compact Dynamic Island: Date · Time · Weather stay anchored in the center while
// prioritized v2 live activities claim the left and right slots cleanly.
Item {
    id: root
    property var service: null
    property double now: Date.now() / 1000
    property bool micMuted: false
    property bool osdOpen: false
    readonly property var snapshot: service ? service.snapshot : ({})
    readonly property var player: service ? service.activityPlayer : null
    readonly property int approvals: (snapshot.approvals || []).length
    // Suppress duplicate inline OSD bar whenever OsdMeter is open.
    readonly property bool osd: !osdOpen && !!snapshot.osd && snapshot.osd.until > now
    readonly property var calBar: snapshot.calendarBar || null
    readonly property bool meetingSoon: !!calBar
    readonly property color calTint: !calBar ? "#f5f5f7" : (calBar.rank === 1 ? "#ff9f0a" : (calBar.rank === 2 ? "#30d158" : "#d1d1d6"))
    readonly property bool playing: !!player && player.isPlaying
    readonly property bool focusOn: !!service && (service.focusRunning || service.focusStarted)
    readonly property var message: (snapshot.messages || []).find(m => m.at && now - m.at < 90) || null
    readonly property var weather: snapshot.weather || null

    // v2 snapshot contracts (defensive fallbacks)
    readonly property var topActivity: snapshot.activities && snapshot.activities.top ? snapshot.activities.top : null
    readonly property var dictation: snapshot.dictation || null
    readonly property bool dictating: !!dictation && dictation.active === true
    readonly property var dictationBars: dictation && Array.isArray(dictation.bars) ? dictation.bars : []
    readonly property var fleet: snapshot.fleet || null
    readonly property string fleetAlert: fleet && fleet.alertLevel ? fleet.alertLevel : "none"
    readonly property int fleetUnread: fleet && fleet.unreadMail ? fleet.unreadMail : 0
    readonly property bool fleetSignal: fleetAlert !== "none" || fleetUnread > 0
    readonly property color fleetTint: fleetAlert === "urgent" ? "#ff453a" : (fleetAlert === "quota" ? "#ff9f0a" : "#bf5af2")
    readonly property var modeInfo: snapshot.mode || null
    readonly property bool dndOn: !!(modeInfo && modeInfo.dnd)

    // Downloads: supports both legacy array and v2 {activeCount, progress, items} object.
    readonly property var dlRaw: snapshot.downloads
    readonly property int activeDownloads: {
        if (!dlRaw) return 0;
        if (Array.isArray(dlRaw)) return dlRaw.filter(d => d && d.state !== "complete" && d.state !== "interrupted").length;
        return Number(dlRaw.activeCount || 0);
    }
    readonly property real downloadProgress: {
        if (!dlRaw) return 0;
        if (!Array.isArray(dlRaw) && dlRaw.progress !== null && dlRaw.progress !== undefined) {
            return Math.max(0, Math.min(1, Number(dlRaw.progress)));
        }
        const items = Array.isArray(dlRaw) ? dlRaw : (dlRaw.items || []);
        const active = items.filter(d => d && d.state !== "complete" && d.total > 0);
        if (!active.length) return 0.35;
        let rec = 0, tot = 0;
        for (let i = 0; i < active.length; i++) { rec += active[i].received || 0; tot += active[i].total || 0; }
        return tot > 0 ? Math.max(0.05, Math.min(1, rec / tot)) : 0.35;
    }

    readonly property string leftKind: approvals ? "approvals"
        : (dictating ? "dictation"
        : (fleetSignal ? "fleet"
        : (message ? "message"
        : (playing ? "art" : ""))))

    readonly property string rightKind: dictating ? "dictation"
        : (topActivity ? "activity"
        : (activeDownloads > 0 ? "downloads"
        : (osd ? "osd"
        : (meetingSoon ? "meeting"
        : (focusOn ? "focus"
        : (playing ? "wave"
        : (!snapshot.connected ? "connecting" : "")))))))

    readonly property int preferredWidth: Math.round(
        center.implicitWidth
        + (leftSlot.width ? leftSlot.width + 10 : 0)
        + (rightSlot.width ? rightSlot.width + 10 : 0)
        + 32
    )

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
    function activityTint(a) {
        if (!a || !a.tint) return Commons.Color.accent;
        const map = {
            accent: Commons.Color.accent,
            purple: "#bf5af2",
            amber: "#ff9f0a",
            red: "#ff453a",
            green: "#30d158",
            blue: "#0a84ff",
            cyan: "#64d2ff",
            neutral: "#d1d1d6",
            orange: "#ff9f0a",
            pink: "#ff375f"
        };
        const key = String(a.tint).toLowerCase();
        return map[key] !== undefined ? map[key] : a.tint;
    }

    readonly property var activeLocale: Qt.locale(Commons.I18n.formatLocale)
    readonly property string dateText: new Date(now * 1000).toLocaleString(activeLocale, "ddd MMM d")
    readonly property string timeText: new Date(now * 1000).toLocaleString(activeLocale, "h:mm AP")

    readonly property string headline: {
        const parts = [];
        if (micMuted) parts.push("Microphone muted");
        if (approvals) parts.push(approvals + " approval" + (approvals === 1 ? "" : "s") + " waiting");
        if (dictating) parts.push("Dictation " + (dictation.state || "active"));
        if (topActivity && topActivity.label) parts.push(topActivity.label);
        if (fleetUnread > 0) parts.push(fleetUnread + " fleet mail");
        if (activeDownloads > 0) parts.push(activeDownloads + " downloading");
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
        width: root.leftKind === "approvals" ? approvalsRow.implicitWidth
             : (root.leftKind === "fleet" ? fleetRow.implicitWidth
             : (root.leftKind ? 20 : 0))

        Row {
            id: approvalsRow
            visible: root.leftKind === "approvals"
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            Rectangle {
                width: 8; height: 8; radius: 4; color: "#ff453a"; anchors.verticalCenter: parent.verticalCenter
                SequentialAnimation on opacity {
                    running: root.leftKind === "approvals" && Style.duration(1) > 0
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.3; duration: Style.duration(600) }
                    NumberAnimation { to: 1; duration: Style.duration(600) }
                }
            }
            IslandText { text: root.approvals; color: "#ff6961"; font.pixelSize: 12; font.weight: Font.Bold; anchors.verticalCenter: parent.verticalCenter }
        }

        // Dictation active mic badge
        Rectangle {
            visible: root.leftKind === "dictation"
            anchors.verticalCenter: parent.verticalCenter
            width: 18; height: 18; radius: 9
            color: root.dictation?.state === "done" ? "#30d158" : (root.dictation?.state === "transcribing" ? "#ff9f0a" : "#ff453a")
            Glyph {
                anchors.centerIn: parent
                text: root.dictation?.state === "done" ? "check" : "mic"
                size: 12; color: "#000000"
            }
        }

        // Unified AI fleet pulse / unread mail badge
        Row {
            id: fleetRow
            visible: root.leftKind === "fleet"
            anchors.verticalCenter: parent.verticalCenter
            spacing: 4
            Rectangle {
                width: 8; height: 8; radius: 4; color: root.fleetTint; anchors.verticalCenter: parent.verticalCenter
                SequentialAnimation on opacity {
                    running: root.leftKind === "fleet" && (root.fleetAlert === "active" || root.fleetAlert === "urgent") && Style.duration(1) > 0
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.35; duration: Style.duration(700) }
                    NumberAnimation { to: 1; duration: Style.duration(700) }
                }
            }
            IslandText {
                visible: root.fleetUnread > 0
                text: root.fleetUnread
                color: root.fleetTint
                font.pixelSize: 11; font.weight: Font.Bold; font.features: ({"tnum": 1})
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        // Album art or iMessage avatar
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

    // ---- centre: date · time · weather (always anchored)
    Row {
        id: center
        anchors.verticalCenter: parent.verticalCenter
        x: Math.round(leftSlot.x + (leftSlot.width ? leftSlot.width + 10 : 0) + ((rightSlot.x - (rightSlot.width ? 10 : 0)) - (leftSlot.x + (leftSlot.width ? leftSlot.width + 10 : 0)) - implicitWidth) / 2)
        spacing: 6
        Glyph {
            visible: root.micMuted
            anchors.verticalCenter: parent.verticalCenter
            text: "mic_off"; size: 13; color: "#ff453a"
            Accessible.name: "Microphone muted"
        }
        Glyph {
            visible: root.dndOn
            anchors.verticalCenter: parent.verticalCenter
            text: "do_not_disturb_on"; size: 12; color: "#bf5af2"
            Accessible.name: "Do Not Disturb active"
        }
        IslandText {
            anchors.verticalCenter: parent.verticalCenter
            text: root.dateText + "  ·  " + root.timeText
            font.pixelSize: 11; font.weight: Font.Medium; font.features: ({"tnum": 1})
            color: "#f5f5f7"
        }
        IslandText { visible: !!root.weather; anchors.verticalCenter: parent.verticalCenter; text: "·"; font.pixelSize: 11; color: Commons.Color.muted }
        IslandText {
            visible: !!root.weather
            anchors.verticalCenter: parent.verticalCenter
            text: root.weather ? root.weather.temp + "°" : ""
            font.pixelSize: 11; font.weight: Font.Medium
        }
        Glyph {
            visible: !!root.weather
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
        width: root.rightKind === "dictation" ? dictationRow.implicitWidth
             : (root.rightKind === "activity" ? activityRow.implicitWidth
             : (root.rightKind === "downloads" ? dlRing.width
             : (root.rightKind === "wave" ? 22
             : (root.rightKind === "connecting" ? 16
             : (root.rightKind ? rightRow.implicitWidth : 0)))))

        // Live dictation real-time waveform + state/snippet
        Row {
            id: dictationRow
            visible: root.rightKind === "dictation"
            anchors.verticalCenter: parent.verticalCenter
            spacing: 5
            Waveform {
                anchors.verticalCenter: parent.verticalCenter
                playing: root.dictating && root.dictation?.state === "listening"
                levels: root.dictationBars
                maxHeight: 14; bars: 5; barWidth: 2.4
                color: root.dictation?.state === "done" ? "#30d158" : (root.dictation?.state === "transcribing" ? "#ff9f0a" : "#ff453a")
            }
            IslandText {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, 120)
                font.pixelSize: 10; font.weight: Font.DemiBold
                color: root.dictation?.state === "done" ? "#30d158" : "#f5f5f7"
                text: root.dictation?.snippet || (root.dictation?.state === "transcribing" ? "Transcribing…" : "Listening")
            }
        }

        // Generic v2 Live-Activity slot (OBS LIVE/REC, 3D printer progress, custom RPC)
        Item {
            id: activityRow
            visible: root.rightKind === "activity"
            anchors.verticalCenter: parent.verticalCenter
            implicitWidth: activityRowInner.implicitWidth
            implicitHeight: Math.max(20, activityRowInner.implicitHeight)
            width: implicitWidth
            height: implicitHeight
            Row {
                id: activityRowInner
                anchors.verticalCenter: parent.verticalCenter
                spacing: 5
                Glyph {
                    visible: !!(root.topActivity && root.topActivity.icon)
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.topActivity?.icon || ""
                    size: 13
                    color: root.activityTint(root.topActivity)
                }
                Rectangle {
                    visible: !(root.topActivity && root.topActivity.icon)
                    width: 7; height: 7; radius: 3.5
                    anchors.verticalCenter: parent.verticalCenter
                    color: root.activityTint(root.topActivity)
                    SequentialAnimation on opacity {
                        running: root.rightKind === "activity" && Style.duration(1) > 0
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.35; duration: Style.duration(650) }
                        NumberAnimation { to: 1; duration: Style.duration(650) }
                    }
                }
                IslandText {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(implicitWidth, 145)
                    font.pixelSize: 11; font.weight: Font.DemiBold; font.features: ({"tnum": 1})
                    color: root.activityTint(root.topActivity)
                    text: root.topActivity ? (root.topActivity.label || "") : ""
                }
                Rectangle {
                    visible: root.topActivity && root.topActivity.progress !== null && root.topActivity.progress !== undefined
                    anchors.verticalCenter: parent.verticalCenter
                    width: 28; height: 4; radius: 2; color: "#3a3a3c"
                    Rectangle {
                        width: parent.width * Math.max(0, Math.min(1, Number(root.topActivity?.progress || 0)))
                        height: parent.height; radius: 2
                        color: root.activityTint(root.topActivity)
                        Behavior on width { NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic } }
                    }
                }
            }
            MouseArea {
                anchors.fill: parent
                enabled: root.rightKind === "activity" && !!(root.topActivity && root.topActivity.clickOp)
                cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: {
                    if (root.service && root.topActivity && root.topActivity.id) {
                        root.service.command("activity.click", {
                            id: root.topActivity.id
                        });
                    }
                }
            }
        }

        // Circular download progress ring
        Canvas {
            id: dlRing
            visible: root.rightKind === "downloads"
            anchors.verticalCenter: parent.verticalCenter
            width: 18; height: 18
            property real progress: root.downloadProgress
            onProgressChanged: if (visible) requestPaint()
            onVisibleChanged: if (visible) requestPaint()
            onPaint: {
                const ctx = getContext("2d");
                ctx.reset();
                const cx = width / 2, cy = height / 2, r = 6.5;
                ctx.lineWidth = 2.2;
                ctx.strokeStyle = "#3a3a3c";
                ctx.beginPath();
                ctx.arc(cx, cy, r, 0, Math.PI * 2);
                ctx.stroke();
                ctx.strokeStyle = "#0a84ff";
                ctx.lineCap = "round";
                ctx.beginPath();
                ctx.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * Math.max(0.05, Math.min(1, progress)));
                ctx.stroke();
            }
            Glyph { anchors.centerIn: parent; text: "arrow_downward"; size: 9; color: "#f5f5f7" }
        }

        Waveform {
            visible: root.rightKind === "wave"
            anchors.centerIn: parent
            playing: root.playing
            maxHeight: 14; bars: 5; barWidth: 2.4
        }
        Glyph { visible: root.rightKind === "connecting"; anchors.centerIn: parent; text: "sync"; size: 14; color: Commons.Color.muted }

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
                Rectangle {
                    width: parent.width * Math.max(0, Math.min(100, root.snapshot.osd?.value || 0)) / 100
                    height: parent.height; radius: 2; color: "#f5f5f7"
                    Behavior on width { NumberAnimation { duration: Style.duration(140); easing.type: Easing.OutCubic } }
                }
            }
            IslandText {
                visible: root.rightKind !== "osd"
                anchors.verticalCenter: parent.verticalCenter
                width: Math.min(implicitWidth, 175)
                font.pixelSize: 11; font.weight: Font.DemiBold; font.features: ({"tnum": 1})
                color: root.rightKind === "meeting" ? root.calTint : (root.service?.focusMode === "break" ? "#30d158" : "#ff9f0a")
                text: root.rightKind === "meeting" ? (root.calBar ? root.calBar.label : "")
                      : (root.service ? root.clock(root.service.focusLeft) : "")
            }
        }
    }
}
