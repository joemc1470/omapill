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
    property var snapshot: ({connected: false, approvals: [], files: [], clipboard: [], meetings: [], downloads: [], usage: [], settings: {}, system: {}})
    property string error: ""
    property int sequence: 0
    property int restarts: 0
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
    readonly property string executable: Qt.resolvedUrl("bin/omapill").toString().replace(/^file:\/\//, "")
    signal actionFinished(string action)
    signal previewReady(string identity, string url)
    signal actionResult(string action, var result)
    signal actionFailed(string action, string error)
    property var pending: ({})

    function command(action, data) {
        if (!bridge.running) { error = "OmaPill is reconnecting"; return; }
        const id = String(++sequence);
        pending[id] = action;
        bridge.write(JSON.stringify({id: id, op: action, data: data || {}}) + "\n");
    }
    function setting(key, value) { command("settings.set", {key: key, value: value}); }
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
                    if (!message) return;
                    if (message.type === "state" && message.state) { root.snapshot = message.state; root.restarts = 0; }
                    else if (message.type === "error") {
                        const failed = root.pending[message.id] || "";
                        root.error = message.error; delete root.pending[message.id];
                        if (failed) root.actionFailed(failed, message.error || "");
                    }
                    else if (message.type === "result") {
                        const action = root.pending[message.id] || "";
                        delete root.pending[message.id]; root.error = ""; root.actionFinished(action);
                        if (action === "clipboard.preview" && message.result) root.previewReady(message.result.id, message.result.url);
                        root.actionResult(action, message.result);
                    }
                } catch (e) { root.error = "Invalid response from OmaPill"; }
            }
        }
        stderr: SplitParser { onRead: data => { root.error = data; } }
        onExited: (code, status) => {
            root.snapshot = Object.assign({}, root.snapshot, {connected: false, approvals: []});
            root.error = "OmaPill bridge stopped (" + code + ")";
            if (++root.restarts <= 3) retry.start();
        }
    }
    Timer { id: retry; interval: 2000; onTriggered: bridge.running = true }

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
