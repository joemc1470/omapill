import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import Quickshell.Services.Mpris

Item {
    id: root
    property var shell: null
    property var manifest: null
    property var pluginRegistry: null
    property string omarchyPath: ""

    function defaultSnapshot() {
        return {
            connected: false,
            approvals: [],
            files: [],
            clipboard: [],
            meetings: [],
            downloads: [],
            usage: [],
            settings: {},
            system: {},
            activities: {items: [], top: null},
            fleet: {agents: [], unreadMail: 0, latestMail: null, alertLevel: "none"},
            mode: {active: "coding", auto: true, dnd: false},
            homelab: {enabled: false, printers: [], lights: [], obs: {connected: false, streaming: false, recording: false, timecode: "", scene: "", scenes: [], micMuted: false}, unraid: {status: "", arrayPct: 0}},
            dictation: {active: false, state: "idle", bars: [0, 0, 0, 0, 0], snippet: "", mode: ""}
        };
    }

    property var snapshot: defaultSnapshot()
    property string error: ""
    property int sequence: 0
    property int restarts: 0
    readonly property var backoffMs: [1000, 2000, 4000, 8000, 15000]
    property string selectedPlayer: ""
    readonly property var players: Mpris.players.values
    readonly property var player: {
        let chosen = players.find(p => p.dbusName === selectedPlayer);
        return chosen || players.find(p => p.isPlaying) || players[0] || null;
    }
    // Plexamp's own MPRIS object (targets Plexamp even when a browser is also playing).
    readonly property var plexampPlayer: players.find(p => /plexamp/i.test(p.identity || "") || /plexamp/i.test(p.dbusName || "")) || null
    // What the compact island shows: Plexamp wins whenever it is playing.
    readonly property var activityPlayer: plexampPlayer && plexampPlayer.isPlaying ? plexampPlayer : player
    readonly property string executable: decodeURIComponent(Qt.resolvedUrl("bin/omapill").toString().replace(/^file:\/\//, ""))
    signal actionFinished(string action)
    signal previewReady(string identity, string url)
    signal actionResult(string action, var result, string id)
    signal actionFailed(string action, string error, string id)
    property var pending: ({})
    property var pendingDeadlines: ({})
    property bool hasPending: false
    readonly property int rpcTimeoutMs: 20000

    function timeoutForAction(action) {
        if (action === "drop.action" || action === "taildrop.send" || action === "taildrop.sendPath") return 615000;
        if (action === "calendar.connect" || action === "calendar.grantWrite" || action === "files.pick") return 375000;
        if (action === "screenshot" || action === "taildrop.receive" || action === "usage.refresh") return 135000;
        return root.rpcTimeoutMs;
    }

    function _syncPendingFlag() {
        root.hasPending = Object.keys(root.pending || {}).length > 0;
    }

    function expireStalePending(nowMs) {
        const now = nowMs !== undefined ? nowMs : Date.now();
        const ids = Object.keys(root.pending || {});
        for (let i = 0; i < ids.length; i++) {
            const id = ids[i];
            const deadline = root.pendingDeadlines[id] || 0;
            if (deadline > 0 && now >= deadline) {
                const action = root.pending[id];
                delete root.pending[id];
                delete root.pendingDeadlines[id];
                if (action) {
                    root.error = "OmaPill request timed out (" + action + ")";
                    root.actionFailed(action, "Request timed out", id);
                }
            }
        }
        root._syncPendingFlag();
    }

    function applySnapshot(data) {
        if (!data || typeof data !== "object") return;
        root.snapshot = Object.assign(defaultSnapshot(), data);
        root.restarts = 0;
        root.error = "";
    }

    function mergeDelta(patch) {
        if (!patch || typeof patch !== "object") return;
        const next = Object.assign(defaultSnapshot(), root.snapshot || {});
        const keys = Object.keys(patch);
        for (let i = 0; i < keys.length; i++) {
            next[keys[i]] = patch[keys[i]];
        }
        root.snapshot = next;
        root.restarts = 0;
    }

    function settlePendingOnExit(reason) {
        const ids = Object.keys(root.pending || {});
        const prev = root.pending || {};
        root.pending = ({});
        root.pendingDeadlines = ({});
        root.hasPending = false;
        for (let i = 0; i < ids.length; i++) {
            const action = prev[ids[i]];
            if (action) root.actionFailed(action, reason, ids[i]);
        }
    }

    function nextBackoffMs() {
        const idx = Math.max(0, Math.min(root.restarts, root.backoffMs.length - 1));
        return root.backoffMs[idx];
    }

    function command(action, data) {
        if (!bridge.running) {
            error = "OmaPill is reconnecting";
            actionFailed(action, error, "");
            return "";
        }
        const id = String(++sequence);
        pending[id] = action;
        const timeoutMs = root.timeoutForAction(action);
        pendingDeadlines[id] = Date.now() + timeoutMs;
        root.hasPending = true;
        bridge.write(JSON.stringify({id: id, op: action, data: data || {}}) + "\n");
        return id;
    }
    function setting(key, value) { command("settings.set", {key: key, value: value}); }
    function setMode(name) { command("mode.set", {mode: name}); }
    function playPause() { if (player) player.togglePlaying(); }
    function next() { if (player && player.canGoNext) player.next(); }
    function previous() { if (player && player.canGoPrevious) player.previous(); }

    Process {
        id: bridge
        command: ["python3", "-B", root.executable, "serve"]
        running: true
        stdinEnabled: true
        stdout: SplitParser {
            onRead: data => {
                try {
                    const message = JSON.parse(data);
                    if (!message || typeof message !== "object") return;
                    if (message.type === "state" && message.state) {
                        root.applySnapshot(message.state);
                    } else if (message.type === "snapshot" && message.data) {
                        root.applySnapshot(message.data);
                    } else if (message.type === "delta" && message.patch) {
                        root.mergeDelta(message.patch);
                    } else if (message.type === "error") {
                        const reqId = message.id !== undefined && message.id !== null ? String(message.id) : "";
                        const failed = root.pending[reqId] || "";
                        root.error = message.error || "Unknown error";
                        delete root.pending[reqId];
                        delete root.pendingDeadlines[reqId];
                        root._syncPendingFlag();
                        if (failed) root.actionFailed(failed, message.error || "", reqId);
                    } else if (message.type === "result") {
                        const reqId = message.id !== undefined && message.id !== null ? String(message.id) : "";
                        const action = root.pending[reqId] || "";
                        delete root.pending[reqId];
                        delete root.pendingDeadlines[reqId];
                        root._syncPendingFlag();
                        root.error = "";
                        root.actionFinished(action);
                        if (action === "clipboard.preview" && message.result) root.previewReady(message.result.id, message.result.url);
                        root.actionResult(action, message.result, reqId);
                    } else if (!message.type && message.connected !== undefined) {
                        root.applySnapshot(message);
                    }
                } catch (e) { root.error = "Invalid response from OmaPill"; }
            }
        }
        stderr: SplitParser { onRead: data => { root.error = data; } }
        onExited: (code, status) => {
            const msg = "OmaPill bridge stopped (" + code + ")";
            root.settlePendingOnExit(msg);
            root.snapshot = Object.assign({}, root.snapshot, {connected: false, approvals: []});
            root.error = msg;
            retry.interval = root.nextBackoffMs();
            root.restarts = Math.min(root.restarts + 1, root.backoffMs.length);
            retry.restart();
        }
    }
    Timer { id: retry; interval: 1000; repeat: false; onTriggered: bridge.running = true }
    // Runs ONLY while at least one RPC is pending (zero idle wakeups when idle).
    Timer { id: pendingTimeoutTimer; interval: 2000; repeat: true; running: root.hasPending; onTriggered: root.expireStalePending() }

    // A Hyprland config reload drops runtime binds: ask the bridge to re-bind quick add.
    Connections {
        target: Hyprland
        function onRawEvent(event) { if (event.name === "configreloaded") shortcutRebind.restart(); }
    }
    Timer { id: shortcutRebind; interval: 400; onTriggered: root.command("shortcut.apply") }

    // --- Island summon relay (Panel.qml -> the Widget on the requested screen) ---
    property int openIslands: 0            // islands currently expanded, any monitor
    signal summonRequested(string screenName, string card, string mode)
    signal closeRequested()
    function summon(screenName, card, mode) { summonRequested(screenName || "", card || "", mode || ""); }
    function requestClose() { closeRequested(); }

    // --- Focus timer: shared by every monitor's island ---
    readonly property var settings: snapshot && snapshot.settings ? snapshot.settings : ({})
    readonly property string activeMode: snapshot && snapshot.mode && snapshot.mode.active ? snapshot.mode.active : "coding"
    readonly property int focusMinutes: settings.focusMinutes || 25
    readonly property int breakMinutes: settings.breakMinutes || 5
    readonly property bool focusSound: settings.focusSound !== false
    property string focusMode: "focus"
    property bool focusRunning: false
    property bool focusStarted: false
    property double focusEndsAt: 0
    property int focusLeft: focusMinutes * 60
    readonly property int focusTotal: (focusMode === "focus" ? focusMinutes : breakMinutes) * 60
    onFocusTotalChanged: if (!focusStarted) focusLeft = focusTotal
    function focusToggle() {
        if (focusRunning) { focusRunning = false; focusLeft = Math.max(0, Math.round(focusEndsAt - Date.now() / 1000)); return; }
        if (focusLeft <= 0) focusLeft = focusTotal;
        focusEndsAt = Date.now() / 1000 + focusLeft; focusRunning = true; focusStarted = true;
    }
    function focusReset() { focusRunning = false; focusStarted = false; focusLeft = focusTotal; }
    function focusSetMode(mode) { focusRunning = false; focusStarted = false; focusMode = mode; focusLeft = focusTotal; }
    Timer {
        interval: 250; repeat: true; running: root.focusRunning
        onTriggered: {
            root.focusLeft = Math.max(0, Math.round(root.focusEndsAt - Date.now() / 1000));
            if (root.focusLeft > 0) return;
            root.focusRunning = false; root.focusStarted = false;
            if (root.focusSound) chime.running = true;
            root.focusMode = root.focusMode === "focus" ? "break" : "focus";
            root.focusLeft = root.focusTotal;
        }
    }
    Process { id: chime; command: ["pw-play", "/usr/share/sounds/freedesktop/stereo/complete.oga"] }
}
