import QtQuick
import QtQuick.Effects
import Quickshell
import Quickshell.Hyprland
import Quickshell.Wayland
import Quickshell.Bluetooth
import Quickshell.Services.Pipewire
import qs.Ui
import qs.Commons
import qs.Commons as Commons

// OmaPill v2: Dynamic Island with zero-aim Fitts's Law hit target, lazy expanded loaders,
// minute-aligned clock, Omarchy-native motion, and zero-expand compact pill gestures.
BarWidget {
    id: root
    moduleName: "io.github.joemc1470.omapill"
    readonly property var service: bar?.shell?.serviceFor("io.github.joemc1470.omapill") || null
    readonly property var snapshot: service ? service.snapshot : ({})
    property bool popupOpen: false
    property bool pinnedOpen: false
    // "shelf" | "prompter" | "quickadd" | "modes" | live activities: "toast" | "approval" | "osd" | "device" | "drop" | "hello"
    property string mode: "shelf"
    readonly property bool passive: ["toast", "osd", "device", "hello"].indexOf(mode) >= 0

    // State cached on Widget so lazy Loaders initialize cleanly on activation.
    property var toastMessage: null
    property string pendingCard: ""
    property bool pendingEdit: false
    property bool pendingSettings: false
    property string quickAddDay: ""
    property string osdKind: "volume"
    property real osdValue: 0
    property bool osdMuted: false
    property string osdLabel: ""
    property var deviceTarget: null
    property var dropUrls: []
    property int helloPlaySeq: 0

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
    readonly property color accent: Commons.Color.accent

    // Bar slot follows the compact island so neighbours slide instead of being covered.
    implicitWidth: vertical ? barSize : compact.preferredWidth + Style.space(12) * 2
    implicitHeight: barSize
    Behavior on implicitWidth { NumberAnimation { duration: Style.duration(260); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
    activeFocusOnTab: true

    // Vertical-bar fallback button (prevents blank bar slot when bar is vertical).
    WidgetButton {
        id: verticalTrigger
        visible: root.vertical
        anchors.fill: parent
        bar: root.bar
        text: root.approvals.length > 0 ? String(root.approvals.length) : "󰀻"
        active: root.approvals.length > 0 || root.expanded
        tooltipText: "OmaPill — " + compact.headline
        onPressed: function(mouseButton) {
            if (mouseButton === Qt.RightButton) root.openModeSwitcher();
            else if (root.expanded) root.close();
            else root.show(true);
        }
    }

    function close() {
        activityTimer.stop();
        popupOpen = false;
        pinnedOpen = false;
        mode = "shelf";
        pendingCard = "";
        pendingEdit = false;
        pendingSettings = false;
        dropUrls = [];
        if (shelfLoader.item) shelfLoader.item.reset();
        if (dropLoader.item) dropLoader.item.reset();
    }

    function show(pinned, card) {
        activityTimer.stop();
        if (mode !== "shelf" && mode !== "prompter") mode = "shelf";
        if (card) {
            pendingCard = card;
            if (shelfLoader.item) shelfLoader.item.reveal(card);
        }
        popupOpen = true;
        pinnedOpen = pinnedOpen || pinned;
        if (pinned) keyScope.forceActiveFocus();
    }

    function startPrompter() { mode = "prompter"; show(true); }

    function startQuickAdd(day) {
        activityTimer.stop();
        quickAddDay = day || "";
        mode = "quickadd";
        popupOpen = true;
        pinnedOpen = true;
        if (quickAddLoader.item) quickAddLoader.item.open(quickAddDay);
    }

    function openModeSwitcher() {
        activityTimer.stop();
        mode = "modes";
        popupOpen = true;
        pinnedOpen = true;
        keyScope.forceActiveFocus();
    }

    function canInterrupt() {
        return !popupOpen
            || (mode !== "shelf" && mode !== "prompter" && mode !== "quickadd" && mode !== "modes")
            || (!pinnedOpen && mode === "shelf" && !surfaceHover.hovered);
    }

    function activity(kind, holdMs) {
        if (!canInterrupt()) return false;
        mode = kind;
        popupOpen = true;
        pinnedOpen = false;
        if (holdMs > 0) activityTimer.run(holdMs); else activityTimer.stop();
        return true;
    }

    function adjustVolume(deltaPct) {
        if (sinkAudio) {
            const next = Math.max(0, Math.min(1.0, (sinkAudio.volume || 0) + deltaPct / 100.0));
            sinkAudio.muted = false;
            sinkAudio.volume = next;
            showOsd("volume", Math.round(next * 100), false, "Volume");
        } else if (service) {
            const cur = snapshot.system?.volume?.percent ?? 50;
            const next = Math.max(0, Math.min(100, Math.round(cur + deltaPct)));
            service.command("audio.set", {value: next});
            showOsd("volume", next, false, "Volume");
        }
    }

    function adjustBrightness(deltaPct) {
        const cur = snapshot.system?.brightness ?? 50;
        const next = Math.max(1, Math.min(100, Math.round(cur + deltaPct)));
        if (service) service.command("brightness.set", {value: next});
        showOsd("brightness", next, false, "Brightness");
    }

    function toggleMicMute() {
        if (sourceAudio) {
            sourceAudio.muted = !sourceAudio.muted;
        } else if (service) {
            service.command("obs.action", {action: "toggleMute"});
        }
    }

    Keys.onReturnPressed: show(true)
    Keys.onSpacePressed: show(true)
    Keys.onEscapePressed: close()
    Accessible.name: "OmaPill: " + compact.headline
    Accessible.role: Accessible.Button

    // Minute-aligned clock timer: ticks once per minute when collapsed/idle; switches to 1s
    // ONLY when focus timer, OSD, approval countdown, dictation, or expanded shelf is active.
    readonly property bool fastClock: root.expanded
        || (!!root.service && root.service.focusRunning)
        || root.approvals.length > 0
        || !!(root.snapshot.dictation && root.snapshot.dictation.active)
    function msUntilNextMinute() {
        const ms = Date.now() % 60000;
        return Math.max(250, 60000 - ms + 50);
    }
    Timer {
        id: clockTimer
        running: true
        repeat: false
        interval: root.fastClock ? 1000 : root.msUntilNextMinute()
        onTriggered: {
            root.now = Date.now() / 1000;
            interval = root.fastClock ? 1000 : root.msUntilNextMinute();
            restart();
        }
    }
    onFastClockChanged: {
        root.now = Date.now() / 1000;
        clockTimer.interval = root.fastClock ? 1000 : root.msUntilNextMinute();
        clockTimer.restart();
    }

    Connections {
        target: root.service
        function onSummonRequested(screenName, card, mode) {
            const mine = notch.screen ? notch.screen.name : "";
            if (screenName && screenName !== mine) return;
            if (!screenName && Quickshell.screens.length && Quickshell.screens[0].name !== mine) return;
            if (mode === "teleprompter") { root.startPrompter(); return; }
            if (mode === "quickadd") { root.startQuickAdd(""); return; }
            if (mode === "modes") { root.openModeSwitcher(); return; }
            if (mode === "hello") {
                root.close();
                root.helloPlaySeq++;
                root.activity("hello", Style.duration(2300) + 1300);
                return;
            }
            if (mode === "drop") { root.close(); root.mode = "drop"; root.popupOpen = true; root.pinnedOpen = true; return; }
            if (mode === "device") {
                const list = Bluetooth.devices.values || [];
                root.deviceTarget = list.find(d => d.connected) || list.find(d => /bud|pod|head|ear/i.test(d.name || "")) || null;
                if (root.deviceTarget || root.snapshot.pods) root.activity("device", 4500);
                return;
            }
            root.pendingEdit = (mode === "tray");
            root.pendingSettings = (mode === "settings");
            root.show(true, card);
            if (shelfLoader.item) {
                if (mode === "tray") shelfLoader.item.editing = true;
                if (mode === "settings") shelfLoader.item.settingsOpen = true;
            }
        }
        function onCloseRequested() { root.close(); }
        function onActionResult(action, result, id) {
            if (action !== "activity.click" || !result || typeof result !== "object") return;
            if (!root.focusedScreen) return;
            const nav = String(result.action || "");
            if (nav === "shelf.open") {
                root.show(true, String(result.card || ""));
            } else if (nav === "homelab.open") {
                root.show(true, "homelab");
            } else if (nav === "dictation.toggle") {
                if (root.expanded) root.close();
                else root.show(true, "");
            }
        }
    }

    // ---- live activity triggers ------------------------------------------------------
    readonly property bool suppressNonCriticalToasts: {
        const m = root.snapshot.mode?.active || "coding";
        return !!(root.snapshot.mode?.dnd) || m === "streaming" || m === "meeting" || m === "focus";
    }
    readonly property string latestMessageId: ((snapshot.messages || [])[0] || {}).id || ""
    property string toastedId: ""
    onLatestMessageIdChanged: {
        const m = (snapshot.messages || [])[0];
        if (!m || m.id === toastedId) return;
        toastedId = m.id;
        if (root.suppressNonCriticalToasts) return;
        if (!m.at || Date.now() / 1000 - m.at > 30 || !focusedScreen) return;
        toastMessage = m;
        activity("toast", 5500);
    }

    readonly property var approvals: snapshot.approvals || []
    property var dismissedApprovals: ({})
    onApprovalsChanged: {
        const fresh = approvals.filter(a => !dismissedApprovals[a.id]);
        if (fresh.length && focusedScreen && mode !== "approval") {
            activity("approval", 0);
            Qt.callLater(() => keyScope.forceActiveFocus());
        }
        if (!approvals.length && mode === "approval") close();
    }
    function dismissApprovals() { approvals.forEach(a => dismissedApprovals[a.id] = true); close(); }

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
        osdKind = kind; osdValue = value; osdMuted = !!muted; osdLabel = label || "";
        const hold = kind === "mic" ? 1500 : 1600;
        if (mode === "osd") activityTimer.run(hold); else activity("osd", hold);
    }

    Instantiator {
        model: Bluetooth.devices
        delegate: Connections {
            required property var modelData
            target: modelData
            function onConnectedChanged() {
                if (!modelData.connected || !root.armed || !root.focusedScreen) return;
                root.deviceTarget = modelData;
                root.activity("device", 4500);
            }
        }
    }

    // Welcome greeting is default-off; plays only when explicitly opted in (welcome === true).
    Timer {
        interval: 900; running: true
        onTriggered: {
            const started = root.snapshot.started || 0;
            if (root.snapshot.settings?.welcome !== true || !root.focusedScreen) return;
            if (Date.now() / 1000 - started > 20) return;
            root.helloPlaySeq++;
            root.activity("hello", Style.duration(2300) + 1300);
        }
    }

    // Dynamic-bounds transparent overlay: shrinks tightly around the compact pill when collapsed,
    // expands to full screen budget only when opened or animating.
    PanelWindow {
        id: notch
        screen: root.QsWindow.window ? root.QsWindow.window.screen : null
        visible: !!root.QsWindow.window && (!root.vertical || root.expanded || island.height > root.compactHeight + 2)
        anchors.top: true
        margins.top: 0
        readonly property bool expandedSurface: root.expanded || island.height > root.compactHeight + 2
        readonly property int maxNotchWidth: Math.min(1160, screen ? screen.width - 16 : 1160)
        readonly property int maxNotchHeight: screen ? screen.height - 24 : 900
        implicitWidth: expandedSurface ? maxNotchWidth : Math.min(maxNotchWidth, Math.max(compact.preferredWidth + 48, 300))
        implicitHeight: expandedSurface ? maxNotchHeight : (root.compactTop + root.compactHeight + 16)
        exclusionMode: ExclusionMode.Ignore
        color: "transparent"
        // Zero-aim Fitts's Law: mask extends all the way up to y = 0 so top-edge slams always hit.
        mask: Region { item: hitRegion }
        WlrLayershell.namespace: "omapill-notch"
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.keyboardFocus: root.popupOpen && (root.mode === "quickadd" || root.mode === "approval" || root.mode === "modes")
            ? WlrKeyboardFocus.Exclusive
            : (root.popupOpen && !root.passive ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None)

        HyprlandFocusGrab {
            active: root.pinnedOpen && root.popupOpen
            windows: [notch]
            onCleared: root.close()
        }

        // Top-edge-flush interactive region (y = 0 .. island.y + island.height).
        Item {
            id: hitRegion
            x: island.x
            y: 0
            width: island.width
            height: island.y + island.height

            DropArea {
                anchors.fill: parent
                onEntered: drag => {
                    dropLeave.stop();
                    if (!drag.hasUrls || root.mode === "prompter") return;
                    const list = drag.urls.map(u => String(u));
                    root.dropUrls = list;
                    if (dropLoader.item) dropLoader.item.begin(list);
                    if (root.mode !== "drop") {
                        root.mode = "drop";
                        root.popupOpen = true;
                        root.pinnedOpen = false;
                        activityTimer.stop();
                    }
                }
                onExited: dropLeave.restart()
                onDropped: dropEvent => {
                    if (dropEvent.hasUrls) {
                        const list = dropEvent.urls.map(u => String(u));
                        root.dropUrls = list;
                        if (dropLoader.item) dropLoader.item.accept("tray", list);
                        else if (root.service) root.service.command("files.add", {files: list});
                        dropEvent.acceptProposedAction();
                    }
                }
            }

            // Collapsed pill micro-gestures + click/hover covering y = 0 to pill bottom.
            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
                cursorShape: root.expanded ? Qt.ArrowCursor : Qt.PointingHandCursor
                onClicked: mouse => {
                    if (!root.expanded) {
                        if (mouse.button === Qt.RightButton) {
                            root.openModeSwitcher();
                        } else if (mouse.button === Qt.MiddleButton) {
                            const activeMode = root.service ? root.service.activeMode : "coding";
                            if (activeMode === "streaming" || activeMode === "meeting") root.toggleMicMute();
                            else if (root.service) root.service.playPause();
                        } else {
                            root.show(true);
                        }
                    } else if (root.mode === "shelf" && !root.pinnedOpen && mouse.button === Qt.LeftButton) {
                        root.pinnedOpen = true;
                        keyScope.forceActiveFocus();
                    }
                }
                onWheel: wheel => {
                    if (root.expanded && root.mode !== "osd") {
                        wheel.accepted = false;
                        return;
                    }
                    const step = wheel.angleDelta.y > 0 ? 5 : (wheel.angleDelta.y < 0 ? -5 : 0);
                    if (!step) return;
                    if (wheel.modifiers & Qt.ShiftModifier) root.adjustBrightness(step);
                    else root.adjustVolume(step);
                    wheel.accepted = true;
                }
            }

            HoverHandler {
                id: surfaceHover
                onHoveredChanged: {
                    if (hovered) {
                        closeDelay.stop();
                        if (!root.expanded && root.snapshot.settings?.hover !== false) hoverDelay.start();
                    } else {
                        hoverDelay.stop();
                        if (!root.pinnedOpen && root.mode === "shelf") closeDelay.restart();
                    }
                }
            }
        }

        // Soft theme-accent glow behind the island.
        RectangularShadow {
            x: island.x; y: island.y; width: island.width; height: island.height
            radius: Math.min(island.bottomLeftRadius, height / 2)
            blur: root.expanded ? 26 : 12
            spread: root.expanded ? 1 : 0
            color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, root.expanded ? 0.30 : 0.22)
            Behavior on blur { NumberAnimation { duration: Style.duration(260); easing.type: Easing.OutCubic } }
        }

        Rectangle {
            id: island
            readonly property var activeItem: ({
                shelf: shelfLoader.item,
                prompter: prompterLoader.item,
                quickadd: quickAddLoader.item,
                modes: modesLoader.item,
                toast: toastLoader.item,
                approval: approvalLoader.item,
                osd: osdLoader.item,
                device: deviceLoader.item,
                drop: dropLoader.item,
                hello: helloLoader.item
            })[root.mode] || null
            readonly property int fallbackWidth: ({
                shelf: 740, prompter: 640, quickadd: 560, modes: 440,
                toast: 420, approval: 540, osd: 360, device: 420, drop: 620, hello: 340
            })[root.mode] || 540
            readonly property int fallbackHeight: ({
                shelf: 240, prompter: 250, quickadd: 238, modes: 66,
                toast: 84, approval: 124, osd: 70, device: 76, drop: 184, hello: 128
            })[root.mode] || 200
            readonly property int targetWidth: root.expanded
                ? Math.min(notch.maxNotchWidth, activeItem ? activeItem.preferredWidth : fallbackWidth)
                : compact.preferredWidth
            readonly property int targetHeight: root.expanded
                ? Math.min(notch.maxNotchHeight, activeItem ? activeItem.preferredHeight : fallbackHeight)
                : root.compactHeight
            // 0 = compact, 1 = fully open; cross-fades content from progress > 0.45.
            readonly property real progress: root.expanded && targetHeight > root.compactHeight
                ? Math.max(0, Math.min(1, (height - root.compactHeight) / (targetHeight - root.compactHeight))) : 0
            readonly property bool contentReady: root.expanded && (Style.duration(1) === 0 || progress > 0.45)
            readonly property real topRadius: root.expanded ? 0 : root.compactHeight / 2
            readonly property real bottomRadius: root.expanded ? (activeItem && activeItem.cornerRadius ? activeItem.cornerRadius : 32) : root.compactHeight / 2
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

            // Springs snap instantaneously when Omarchy animations are disabled (Style.duration(1) === 0).
            Behavior on width { enabled: Style.duration(1) > 0; SpringAnimation { spring: 4.2; damping: 0.34; epsilon: 0.4 } }
            Behavior on height { enabled: Style.duration(1) > 0; SpringAnimation { spring: 4.2; damping: 0.36; epsilon: 0.4 } }
            Behavior on y { NumberAnimation { duration: Style.duration(220); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
            Behavior on topLeftRadius { NumberAnimation { duration: Style.duration(220); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
            Behavior on topRightRadius { NumberAnimation { duration: Style.duration(220); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
            Behavior on bottomLeftRadius { NumberAnimation { duration: Style.duration(240); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
            Behavior on bottomRightRadius { NumberAnimation { duration: Style.duration(240); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }

            FocusScope {
                id: keyScope
                anchors.fill: parent
                focus: true
                Keys.onEscapePressed: event => {
                    if (root.mode === "approval") { root.dismissApprovals(); event.accepted = true; return; }
                    if (root.mode === "shelf" && shelfLoader.item && shelfLoader.item.handleEscape()) { event.accepted = true; return; }
                    root.close();
                    event.accepted = true;
                }
                Keys.onPressed: event => {
                    if (root.mode === "approval" && approvalLoader.item && approvalLoader.item.handleKey(event)) {
                        event.accepted = true;
                        return;
                    }
                    if (root.mode === "shelf" && shelfLoader.item && shelfLoader.item.handleKey(event)) {
                        event.accepted = true;
                        return;
                    }
                    if (root.mode === "prompter" && prompterLoader.item && prompterLoader.item.handleKey(event)) {
                        event.accepted = true;
                        return;
                    }
                }

                // Always-live compact pill (the ONLY instantiated component on collapsed startup).
                Compact {
                    id: compact
                    x: Math.round((island.width - width) / 2)
                    width: compact.preferredWidth
                    height: root.compactHeight
                    service: root.service
                    now: root.now
                    micMuted: root.micMuted
                    osdOpen: root.expanded && root.mode === "osd"
                    opacity: !root.expanded && island.height < root.compactHeight + 8 ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
                }

                // Lazy-loaded Shelf
                Loader {
                    id: shelfLoader
                    active: notch.expandedSurface && root.mode === "shelf"
                    readonly property bool shown: root.mode === "shelf" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    enabled: root.mode === "shelf" && root.expanded
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 180 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(180); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        Shelf {
                            id: shelf
                            readonly property int cornerRadius: 32
                            service: root.service
                            now: root.now
                            pinned: root.pinnedOpen
                            maxWidth: notch.maxNotchWidth
                            maxHeight: Math.min(notch.height - 24, Math.round(notch.height * 0.6))
                            Component.onCompleted: {
                                if (root.pendingCard) { reveal(root.pendingCard); root.pendingCard = ""; }
                                if (root.pendingEdit) { editing = true; root.pendingEdit = false; }
                                if (root.pendingSettings) { settingsOpen = true; root.pendingSettings = false; }
                            }
                            onCloseRequested: root.close()
                            onInteracted: root.pinnedOpen = true
                            onPinToggled: { if (root.pinnedOpen) root.close(); else root.pinnedOpen = true; }
                            onPrompterRequested: root.startPrompter()
                            onQuickAddRequested: day => root.startQuickAdd(day)
                        }
                    }
                }

                // Lazy-loaded QuickAdd
                Loader {
                    id: quickAddLoader
                    active: notch.expandedSurface && root.mode === "quickadd"
                    readonly property bool shown: root.mode === "quickadd" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    enabled: root.mode === "quickadd"
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 180 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(180); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        QuickAdd {
                            readonly property int cornerRadius: 32
                            service: root.service
                            active: root.mode === "quickadd" && root.expanded
                            Component.onCompleted: open(root.quickAddDay)
                            onCloseRequested: root.close()
                        }
                    }
                }

                // Lazy-loaded Prompter
                Loader {
                    id: prompterLoader
                    active: notch.expandedSurface && root.mode === "prompter"
                    readonly property bool shown: root.mode === "prompter" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 180 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(180); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        Prompter {
                            readonly property int cornerRadius: 32
                            service: root.service
                            active: root.mode === "prompter" && root.expanded
                            onCloseRequested: root.close()
                        }
                    }
                }

                // Lazy-loaded Quick Mode Switcher (right-click on compact pill)
                Loader {
                    id: modesLoader
                    active: notch.expandedSurface && root.mode === "modes"
                    readonly property bool shown: root.mode === "modes" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 160 : 110); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(160); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        Item {
                            readonly property int preferredWidth: Math.max(420, modeRow.implicitWidth + 44)
                            readonly property int preferredHeight: 62
                            readonly property int cornerRadius: 28
                            readonly property string activeMode: root.snapshot.mode?.active || "coding"
                            Row {
                                id: modeRow
                                anchors.centerIn: parent
                                spacing: 6
                                Repeater {
                                    model: [
                                        {id: "coding", label: "Coding", icon: "code", tint: "#bf5af2"},
                                        {id: "streaming", label: "Stream", icon: "podcasts", tint: "#ff453a"},
                                        {id: "meeting", label: "Meet", icon: "videocam", tint: "#30d158"},
                                        {id: "focus", label: "Focus", icon: "timer", tint: "#ff9f0a"}
                                    ]
                                    IconButton {
                                        required property var modelData
                                        readonly property bool on: parent.parent.activeMode === modelData.id
                                        readonly property color tintColor: Qt.color(modelData.tint)
                                        icon: modelData.icon
                                        label: modelData.label
                                        size: 32; iconSize: 16
                                        fill: on ? Qt.rgba(tintColor.r, tintColor.g, tintColor.b, 0.24) : "#1c1c1e"
                                        tint: on ? modelData.tint : "#d1d1d6"
                                        active: on; activeTint: modelData.tint
                                        onClicked: {
                                            if (root.service) root.service.setMode(modelData.id);
                                            root.close();
                                        }
                                    }
                                }
                                IconButton {
                                    icon: "close"; size: 28; iconSize: 15; tint: "#8e8e93"
                                    Accessible.name: "Close mode switcher"
                                    onClicked: root.close()
                                }
                            }
                        }
                    }
                }

                // Lazy-loaded iMessage Toast
                Loader {
                    id: toastLoader
                    active: notch.expandedSurface && root.mode === "toast"
                    readonly property bool shown: root.mode === "toast" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 160 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(160); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        Toast {
                            message: root.toastMessage
                            onOpenRequested: chat => { if (root.service) root.service.command("imessage.open", {chat: chat}); root.close(); }
                        }
                    }
                }

                // Lazy-loaded ApprovalStrip (steady height, always-visible actions, Y/N/D/Esc)
                Loader {
                    id: approvalLoader
                    active: notch.expandedSurface && root.mode === "approval"
                    readonly property bool shown: root.mode === "approval" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 160 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(160); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        ApprovalStrip {
                            shelfService: root.service
                            approvals: root.approvals
                            now: root.now
                            onDetailsRequested: root.show(true, "")
                            onDismissRequested: root.dismissApprovals()
                        }
                    }
                }

                // Lazy-loaded OsdMeter
                Loader {
                    id: osdLoader
                    active: notch.expandedSurface && root.mode === "osd"
                    readonly property bool shown: root.mode === "osd" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(140); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        OsdMeter {
                            kind: root.osdKind
                            value: root.osdValue
                            muted: root.osdMuted
                            label: root.osdLabel
                        }
                    }
                }

                // Lazy-loaded DeviceToast
                Loader {
                    id: deviceLoader
                    active: notch.expandedSurface && root.mode === "device"
                    readonly property bool shown: root.mode === "device" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 160 : 120); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(160); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        DeviceToast {
                            device: root.deviceTarget
                            pods: root.snapshot.pods || null
                        }
                    }
                }

                // Lazy-loaded DropZones
                Loader {
                    id: dropLoader
                    active: notch.expandedSurface && root.mode === "drop"
                    readonly property bool shown: root.mode === "drop" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(shown ? 140 : 110); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(140); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        DropZones {
                            service: root.service
                            snapshot: root.snapshot
                            Component.onCompleted: if (root.dropUrls.length) begin(root.dropUrls)
                            onDragInside: dropLeave.stop()
                            onDragOutside: dropLeave.restart()
                            onHoldRequested: { root.pinnedOpen = true; keyScope.forceActiveFocus(); }
                            onFinished: delayMs => activityTimer.run(delayMs)
                        }
                    }
                }

                // Lazy-loaded Hello (opt-in greeting)
                Loader {
                    id: helloLoader
                    active: notch.expandedSurface && root.mode === "hello"
                    readonly property bool shown: root.mode === "hello" && island.contentReady
                    x: Math.round((island.width - width) / 2)
                    width: item ? item.preferredWidth : 0
                    height: item ? item.preferredHeight : 0
                    opacity: shown ? 1 : 0
                    scale: shown ? 1.0 : 0.97
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: Style.duration(200); easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: Style.duration(200); easing.type: Easing.Bezier; easing.bezierCurve: Style.easeOut } }
                    sourceComponent: Component {
                        Hello {
                            accent: root.accent
                            readonly property int seq: root.helloPlaySeq
                            Component.onCompleted: play()
                            onSeqChanged: play()
                        }
                    }
                }
            }
        }
    }

    Timer {
        id: activityTimer
        function run(ms) { interval = ms; stop(); start(); }
        onTriggered: {
            if (surfaceHover.hovered && (root.mode === "toast" || root.mode === "device")) { start(); return; }
            if (root.mode !== "shelf" && root.mode !== "prompter" && root.mode !== "quickadd" && root.mode !== "modes") root.close();
        }
    }
    Timer { id: dropLeave; interval: 350; onTriggered: if (root.mode === "drop" && (!dropLoader.item || !dropLoader.item.busy)) root.close() }
    Timer { id: hoverDelay; interval: 280; onTriggered: if (!root.pinnedOpen && !root.popupOpen) root.show(false) }
    Timer { id: closeDelay; interval: 320; onTriggered: if (!root.pinnedOpen && root.mode === "shelf" && !surfaceHover.hovered) root.close() }
}
