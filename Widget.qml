import QtQuick
import QtQuick.Effects
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import Quickshell.Bluetooth
import Quickshell.Services.Pipewire
import qs.Ui
import qs.Commons

// OmaPill as a Droppy/NotchView-style Dynamic Island.
// One black shape morphs between the compact island, the shelf, the teleprompter and
// short live activities (iMessage, approval, volume/brightness meter, Bluetooth device,
// drop zones, the "hello" greeting). Width/height use springs, so a hover-out or new
// event mid-motion retargets the running animation and keeps its velocity.
BarWidget {
    id: root
    moduleName: "io.github.joemc1470.omapill"
    readonly property var service: bar?.shell?.serviceFor("io.github.joemc1470.omapill") || null
    readonly property var snapshot: service ? service.snapshot : ({})
    property bool popupOpen: false
    property bool pinnedOpen: false
    // "shelf" | "prompter" | "quickadd" | live activities: "toast" | "approval" | "osd" | "device" | "drop" | "hello"
    property string mode: "shelf"
    readonly property bool passive: ["toast", "osd", "device", "hello"].indexOf(mode) >= 0
    property var toastMessage: null
    // Lets Panel.qml (summon/hide/toggle) know whether any island is open.
    property bool counted: false
    onExpandedChanged: countOpen(expanded)
    Component.onDestruction: countOpen(false)
    function countOpen(open) {
        if (!service || open === counted) return;
        counted = open;
        service.openIslands = Math.max(0, service.openIslands + (open ? 1 : -1));
    }
    property double now: Date.now() / 1000
    readonly property bool expanded: popupOpen
    readonly property int compactHeight: Math.max(20, Math.min(30, barSize - 4))
    readonly property int compactTop: Math.max(0, Math.round((barSize - compactHeight) / 2))
    readonly property bool focusedScreen: !!notch.screen && Hyprland.focusedMonitor?.name === notch.screen.name
    readonly property color accent: Color.accent

    // Bar slot follows the compact island so neighbours slide instead of being covered.
    implicitWidth: vertical ? barSize : compact.preferredWidth + Style.space(12) * 2
    implicitHeight: barSize
    Behavior on implicitWidth { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
    activeFocusOnTab: true

    function close() {
        activityTimer.stop();
        popupOpen = false; pinnedOpen = false; mode = "shelf"; shelf.reset(); drop.reset();
    }
    function show(pinned, card) {
        activityTimer.stop();
        if (mode !== "shelf" && mode !== "prompter") mode = "shelf";   // quick add included: show() means the shelf
        if (card) shelf.reveal(card);
        popupOpen = true;
        pinnedOpen = pinnedOpen || pinned;
        if (pinned) keyScope.forceActiveFocus();
    }
    function startPrompter() { mode = "prompter"; show(true); }
    // Calendar quick add (Alt+Shift+Space via the bridge's Hyprland bind, or + on the card).
    function startQuickAdd(day) {
        activityTimer.stop();
        mode = "quickadd"; popupOpen = true; pinnedOpen = true;
        quickAdd.open(day || "");
    }
    // A live activity may take the island unless the user has the shelf/prompter/quick add open.
    function canInterrupt() { return !popupOpen || (mode !== "shelf" && mode !== "prompter" && mode !== "quickadd") || (!pinnedOpen && mode === "shelf" && !surfaceHover.hovered); }
    function activity(kind, holdMs) {
        if (!canInterrupt()) return false;
        mode = kind; popupOpen = true; pinnedOpen = false;
        if (holdMs > 0) activityTimer.run(holdMs); else activityTimer.stop();
        return true;
    }
    Keys.onReturnPressed: show(true)
    Keys.onSpacePressed: show(true)
    Keys.onEscapePressed: close()
    Accessible.name: "OmaPill: " + compact.headline
    Accessible.role: Accessible.Button
    Timer { interval: 1000; running: true; repeat: true; onTriggered: root.now = Date.now() / 1000 }

    Connections {
        target: root.service
        function onSummonRequested(screenName, card, mode) {
            const mine = notch.screen ? notch.screen.name : "";
            if (screenName && screenName !== mine) return;
            if (!screenName && Quickshell.screens.length && Quickshell.screens[0].name !== mine) return;
            if (mode === "teleprompter") { root.startPrompter(); return; }
            if (mode === "quickadd") { root.startQuickAdd(""); return; }
            if (mode === "hello") { root.close(); root.activity("hello", hello.duration); hello.play(); return; }
            if (mode === "drop") { root.close(); root.mode = "drop"; root.popupOpen = true; root.pinnedOpen = true; return; }
            if (mode === "device") { device.preview(); if (device.device || device.pods) root.activity("device", 4500); return; }
            root.show(true, card);
            if (mode === "tray") shelf.editing = true;
        }
        function onCloseRequested() { root.close(); }
    }

    // ---- live activity triggers ------------------------------------------------------
    // iMessage (Blip): expand briefly on the focused monitor.
    readonly property string latestMessageId: ((snapshot.messages || [])[0] || {}).id || ""
    property string toastedId: ""
    onLatestMessageIdChanged: {
        const m = (snapshot.messages || [])[0];
        if (!m || m.id === toastedId) return;
        toastedId = m.id;
        if (!m.at || Date.now() / 1000 - m.at > 30 || !focusedScreen) return;
        toastMessage = m;
        activity("toast", 5500);
    }
    // Agent approvals: a persistent strip while any is waiting (Esc/× dismisses until a new one).
    readonly property var approvals: snapshot.approvals || []
    property var dismissedApprovals: ({})
    onApprovalsChanged: {
        const fresh = approvals.filter(a => !dismissedApprovals[a.id]);
        if (fresh.length && focusedScreen && mode !== "approval") activity("approval", 0);
        if (!approvals.length && mode === "approval") close();
    }
    function dismissApprovals() { approvals.forEach(a => dismissedApprovals[a.id] = true); close(); }
    // Volume: straight from Pipewire (instant); brightness/battery: from the bridge.
    PwObjectTracker { objects: [Pipewire.defaultAudioSink, Pipewire.defaultAudioSource].filter(n => !!n) }
    readonly property var sourceAudio: Pipewire.defaultAudioSource?.audio ?? null
    readonly property bool micMuted: !!sourceAudio && sourceAudio.muted
    Connections {
        target: root.sourceAudio
        function onMutedChanged() { root.showOsd("mic", 0, root.sourceAudio.muted); }
    }
    readonly property var sinkAudio: Pipewire.defaultAudioSink?.audio ?? null
    property bool armed: false
    Timer { interval: 2500; running: true; onTriggered: root.armed = true }
    Connections {
        target: root.sinkAudio
        function onVolumeChanged() { root.showOsd("volume", Math.round(root.sinkAudio.volume * 100), root.sinkAudio.muted); }
        function onMutedChanged() { root.showOsd("volume", Math.round(root.sinkAudio.volume * 100), root.sinkAudio.muted); }
    }
    readonly property double bridgeOsdUntil: snapshot.osd?.until || 0
    onBridgeOsdUntilChanged: {
        const o = snapshot.osd;
        if (!o || o.until < Date.now() / 1000 || /volume/i.test(o.label)) return;
        showOsd(/bright/i.test(o.label) ? "brightness" : "battery", o.value, false, o.label);
    }
    function showOsd(kind, value, muted, label) {
        if (!armed || !focusedScreen) return;
        osd.kind = kind; osd.value = value; osd.muted = !!muted; osd.label = label || "";
        const hold = kind === "mic" ? 1500 : 1600;
        if (mode === "osd") activityTimer.run(hold); else activity("osd", hold);
    }
    // Bluetooth audio device connected.
    Instantiator {
        model: Bluetooth.devices
        delegate: Connections {
            required property var modelData
            target: modelData
            function onConnectedChanged() {
                if (!modelData.connected || !root.armed || !root.focusedScreen) return;
                device.device = modelData;
                root.activity("device", 4500);
            }
        }
    }
    // The "hello" greeting on login / shell start.
    Timer {
        interval: 900; running: true
        onTriggered: {
            const started = root.snapshot.started || 0;
            if (root.snapshot.settings?.welcome === false || !root.focusedScreen) return;
            if (Date.now() / 1000 - started > 20) return;
            root.activity("hello", hello.duration); hello.play();
        }
    }

    // Fixed-size transparent surface; only the island shape takes input (mask).
    PanelWindow {
        id: notch
        screen: root.QsWindow.window ? root.QsWindow.window.screen : null
        visible: !!root.QsWindow.window && !root.vertical
        anchors.top: true
        margins.top: 0
        implicitWidth: Math.min(1160, screen ? screen.width - 16 : 1160)
        // Tall enough for a multi-row shelf; transparent and masked, so it costs no input.
        implicitHeight: screen ? screen.height - 24 : 900
        exclusionMode: ExclusionMode.Ignore
        color: "transparent"
        mask: Region { item: island }
        WlrLayershell.namespace: "omapill-notch"
        WlrLayershell.layer: WlrLayer.Overlay
        // Quick add is summoned from the keyboard, so it takes the keyboard outright.
        WlrLayershell.keyboardFocus: root.popupOpen && root.mode === "quickadd" ? WlrKeyboardFocus.Exclusive
                                     : (root.popupOpen && !root.passive ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None)

        // Pinned shelf: clicking anywhere else clears the grab and closes it.
        HyprlandFocusGrab {
            active: root.pinnedOpen && root.popupOpen
            windows: [notch]
            onCleared: root.close()
        }

        // Soft theme-accent glow behind the island (NotchView's rim light).
        RectangularShadow {
            x: island.x; y: island.y; width: island.width; height: island.height
            radius: Math.min(island.bottomLeftRadius, height / 2)
            blur: root.expanded ? 26 : 12
            spread: root.expanded ? 1 : 0
            color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, root.expanded ? 0.30 : 0.22)
            Behavior on blur { NumberAnimation { duration: 300 } }
        }

        Rectangle {
            id: island
            readonly property var content: ({shelf: shelf, prompter: prompter, quickadd: quickAdd, toast: toast, approval: approval, osd: osd, device: device, drop: drop, hello: hello})[root.mode] || shelf
            readonly property int targetWidth: root.expanded ? Math.min(notch.width, content.preferredWidth) : compact.preferredWidth
            readonly property int targetHeight: root.expanded ? Math.min(notch.height, content.preferredHeight) : root.compactHeight
            // 0 = compact, 1 = fully open; drives the content cross-fade.
            readonly property real progress: root.expanded && targetHeight > root.compactHeight
                ? Math.max(0, Math.min(1, (height - root.compactHeight) / (targetHeight - root.compactHeight))) : 0
            readonly property real topRadius: root.expanded ? 0 : root.compactHeight / 2
            readonly property real bottomRadius: root.expanded ? (content.cornerRadius || 32) : root.compactHeight / 2
            x: Math.round((notch.width - width) / 2)
            y: root.expanded ? 0 : root.compactTop
            width: targetWidth
            height: targetHeight
            color: "#000000"
            border.width: 1
            border.color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, root.expanded ? 0.22 : 0.30)
            clip: true
            topLeftRadius: topRadius
            topRightRadius: topRadius
            bottomLeftRadius: bottomRadius
            bottomRightRadius: bottomRadius
            antialiasing: true
            // Springs keep velocity when retargeted mid-motion (interruptible morph).
            Behavior on width { SpringAnimation { spring: 4.2; damping: 0.34; epsilon: 0.4 } }
            Behavior on height { SpringAnimation { spring: 4.2; damping: 0.36; epsilon: 0.4 } }
            Behavior on y { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
            Behavior on topLeftRadius { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
            Behavior on topRightRadius { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
            Behavior on bottomLeftRadius { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }
            Behavior on bottomRightRadius { NumberAnimation { duration: 300; easing.type: Easing.OutCubic } }

            // Files dragged toward the island open the drop zones (below content, so the
            // drop tiles' own DropAreas win once they are showing).
            DropArea {
                anchors.fill: parent
                onEntered: drag => {
                    dropLeave.stop();
                    if (!drag.hasUrls || root.mode === "prompter") return;
                    drop.begin(drag.urls);
                    if (root.mode !== "drop") { root.mode = "drop"; root.popupOpen = true; root.pinnedOpen = false; activityTimer.stop(); }
                }
                onExited: dropLeave.restart()
                onDropped: dropEvent => {
                    if (dropEvent.hasUrls) { drop.accept("tray", dropEvent.urls); dropEvent.acceptProposedAction(); }
                }
            }

            // Background: click toggles/pins; hover peeks.
            MouseArea {
                anchors.fill: parent
                cursorShape: root.expanded ? Qt.ArrowCursor : Qt.PointingHandCursor
                onClicked: {
                    if (!root.expanded) root.show(true);
                    else if (root.mode === "shelf" && !root.pinnedOpen) { root.pinnedOpen = true; keyScope.forceActiveFocus(); }
                }
            }
            HoverHandler {
                id: surfaceHover
                onHoveredChanged: {
                    if (hovered) { closeDelay.stop(); if (!root.expanded && root.snapshot.settings?.hover !== false) hoverDelay.start(); }
                    else { hoverDelay.stop(); if (!root.pinnedOpen && root.mode === "shelf") closeDelay.restart(); }
                }
            }

            FocusScope {
                id: keyScope
                anchors.fill: parent
                focus: true
                Keys.onEscapePressed: root.mode === "approval" ? root.dismissApprovals() : root.close()

                Compact {
                    id: compact
                    x: Math.round((island.width - width) / 2)
                    width: compact.preferredWidth
                    height: root.compactHeight
                    service: root.service
                    now: root.now
                    micMuted: root.micMuted
                    opacity: !root.expanded && island.height < root.compactHeight + 8 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 140 } }
                }
                Shelf {
                    id: shelf
                    readonly property int cornerRadius: 32
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    service: root.service
                    now: root.now
                    pinned: root.pinnedOpen
                    maxWidth: notch.width
                    maxHeight: Math.min(notch.height - 24, Math.round(notch.height * 0.6))
                    opacity: root.mode === "shelf" && island.progress > 0.82 ? 1 : 0
                    visible: opacity > 0
                    enabled: root.mode === "shelf" && root.expanded
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    onCloseRequested: root.close()
                    onInteracted: root.pinnedOpen = true
                    onPinToggled: { if (root.pinnedOpen) root.close(); else root.pinnedOpen = true; }
                    onPrompterRequested: root.startPrompter()
                    onQuickAddRequested: day => root.startQuickAdd(day)
                }
                QuickAdd {
                    id: quickAdd
                    readonly property int cornerRadius: 32
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    service: root.service
                    active: root.mode === "quickadd" && root.expanded
                    opacity: root.mode === "quickadd" && island.progress > 0.82 ? 1 : 0
                    visible: opacity > 0
                    enabled: root.mode === "quickadd"
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    onCloseRequested: root.close()
                }
                Prompter {
                    id: prompter
                    readonly property int cornerRadius: 32
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    service: root.service
                    active: root.mode === "prompter" && root.expanded
                    opacity: root.mode === "prompter" && island.progress > 0.82 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    onCloseRequested: root.close()
                }
                Toast {
                    id: toast
                    readonly property int cornerRadius: 34
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    message: root.toastMessage
                    opacity: root.mode === "toast" && island.progress > 0.82 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    onOpenRequested: chat => { if (root.service) root.service.command("imessage.open", {chat: chat}); root.close(); }
                }
                ApprovalStrip {
                    id: approval
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    shelfService: root.service
                    approvals: root.approvals
                    now: root.now
                    hovered: surfaceHover.hovered
                    opacity: root.mode === "approval" && island.progress > 0.8 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                    onDetailsRequested: root.show(true, "")
                    onDismissRequested: root.dismissApprovals()
                }
                OsdMeter {
                    id: osd
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    opacity: root.mode === "osd" && island.progress > 0.75 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 120 } }
                }
                DeviceToast {
                    id: device
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    pods: root.snapshot.pods || null
                    opacity: root.mode === "device" && island.progress > 0.8 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 150 } }
                }
                DropZones {
                    id: drop
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    service: root.service
                    snapshot: root.snapshot
                    opacity: root.mode === "drop" && island.progress > 0.7 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 130 } }
                    onDragInside: dropLeave.stop()
                    onDragOutside: dropLeave.restart()
                    onHoldRequested: { root.pinnedOpen = true; keyScope.forceActiveFocus(); }
                    onFinished: delayMs => activityTimer.run(delayMs)
                }
                Hello {
                    id: hello
                    x: Math.round((island.width - width) / 2)
                    width: preferredWidth
                    height: preferredHeight
                    accent: root.accent
                    opacity: root.mode === "hello" && island.progress > 0.7 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 220 } }
                }
            }
        }
    }
    Timer {
        id: activityTimer
        function run(ms) { interval = ms; stop(); start(); }
        onTriggered: {
            if (surfaceHover.hovered && (root.mode === "toast" || root.mode === "device")) { start(); return; }
            if (root.mode !== "shelf" && root.mode !== "prompter" && root.mode !== "quickadd") root.close();
        }
    }
    // A drag that leaves the island (and every drop tile) closes the drop zones.
    Timer { id: dropLeave; interval: 350; onTriggered: if (root.mode === "drop" && !drop.busy) root.close() }
    Timer { id: hoverDelay; interval: 200; onTriggered: if (!root.pinnedOpen && !root.popupOpen) root.show(false) }
    Timer { id: closeDelay; interval: 320; onTriggered: if (!root.pinnedOpen && root.mode === "shelf" && !surfaceHover.hovered) root.close() }
}
