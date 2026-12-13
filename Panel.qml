import QtQuick
import Quickshell
import Quickshell.Hyprland

// `omarchy-shell shell summon io.github.joemc1470.omapill '{"tab":"Files"}'` lands here
// ({"mode":"teleprompter"} starts the prompter, {"mode":"quickadd"} the calendar quick add,
// {"mode":"tray"} opens the widget tray, {"mode":"modes"} opens the quick Mode switcher).
Item {
    id: root
    property var shell: null
    property var service: null
    property var manifest: null
    property var pluginRegistry: null
    property string omarchyPath: ""
    readonly property var svc: service || shell?.serviceFor("io.github.joemc1470.omapill") || null
    readonly property bool opened: !!svc && svc.openIslands > 0
    // Old tab names still work; "plexamp" gracefully migrates to merged "nowplaying".
    readonly property var cardFor: ({
        Now: "nowplaying", Files: "files", Clipboard: "clipboard", Meetings: "meetings",
        Agents: "agents", Settings: "controls", Focus: "focus", Plexamp: "nowplaying",
        plexamp: "nowplaying", Teleprompter: "teleprompter", Controls: "controls",
        Calendar: "meetings", Homelab: "homelab", Studio: "homelab", homelab: "homelab"
    })
    function open(payloadJson) {
        let payload = {};
        try { payload = JSON.parse(payloadJson || "{}"); } catch (e) {}
        const screen = payload.screen || Hyprland.focusedMonitor?.name || "";
        const card = cardFor[payload.tab] || cardFor[payload.card] || (Object.values(cardFor).includes(payload.card) ? payload.card : "");
        const mode = ["teleprompter", "tray", "hello", "device", "drop", "quickadd", "modes", "settings"].includes(payload.mode) ? payload.mode : "";
        if (svc) svc.summon(screen, card, mode);
    }
    function close() { if (svc) svc.requestClose(); }
}
