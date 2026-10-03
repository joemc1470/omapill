import QtQuick
import Quickshell
import Quickshell.Hyprland

// `omarchy-shell shell summon io.github.joemc1470.omapill '{"tab":"Files"}'` lands here
// ({"mode":"teleprompter"} starts the prompter, {"mode":"quickadd"} the calendar quick add, {"mode":"tray"} opens the widget tray). The UI lives in
// the bar widget's island, so this only forwards the request to the island on the
// requested (or focused) screen and mirrors its open state for toggle().
Item {
    id: root
    property var shell: null
    property var service: null
    property var manifest: null
    property var pluginRegistry: null
    property string omarchyPath: ""
    readonly property var svc: service || shell?.serviceFor("io.github.joemc1470.omapill") || null
    readonly property bool opened: !!svc && svc.openIslands > 0
    // Old tab names still work and map onto shelf cards.
    readonly property var cardFor: ({Now: "nowplaying", Files: "files", Clipboard: "clipboard", Meetings: "meetings", Agents: "agents", Settings: "controls",
                                     Focus: "focus", Plexamp: "plexamp", Teleprompter: "teleprompter", Controls: "controls", Calendar: "meetings"})
    function open(payloadJson) {
        let payload = {};
        try { payload = JSON.parse(payloadJson || "{}"); } catch (e) {}
        const screen = payload.screen || Hyprland.focusedMonitor?.name || "";
        const card = cardFor[payload.tab] || (Object.values(cardFor).includes(payload.card) ? payload.card : "");
        const mode = ["teleprompter", "tray", "hello", "device", "drop", "quickadd"].includes(payload.mode) ? payload.mode : "";
        if (svc) svc.summon(screen, card, mode);
    }
    function close() { if (svc) svc.requestClose(); }
}
