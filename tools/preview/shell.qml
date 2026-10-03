import QtQuick
import Quickshell
import "data.js" as Data
import "plugin" as P

// Offscreen render of OmaPill's calendar card, quick add and compact island with a fictional calendar
// (no account read, nothing on screen: QT_QPA_PLATFORM=offscreen). On the Omarchy box:
//   w=~/omapill-preview; mkdir -p $w/out && cp tools/preview/* $w && cd $w
//   ln -s /usr/share/omarchy/shell/Commons Commons; ln -s /usr/share/omarchy/shell/Ui Ui; ln -s <checkout> plugin
//   python3 -B fixture.py <checkout> && OUT=$w/out QT_QPA_PLATFORM=offscreen timeout 30s qs -p $w
ShellRoot {
    id: shell
    readonly property string out: Quickshell.env("OUT")
    QtObject {
        id: svc
        property var snapshot: Data.snapshot
        property var activityPlayer: null
        property bool focusRunning: false
        property bool focusStarted: false
        property string focusMode: "focus"
        property int focusLeft: 0
        property var settings: ({})
        property string error: ""
        signal actionResult(string action, var result)
        signal actionFailed(string action, string error)
        function command(op, data) {
            if (op === "calendar.preview") actionResult(op, {ok: true, text: "Fri Oct 2 · 9:30am – 10:30am"});
        }
        function setting(k, v) {}
    }
    QtObject {
        id: fakeShelf
        property var snapshot: Data.snapshot
        property double now: Data.nowMs / 1000
        function act(op, data) {}
        function setting(k, v) {}
        function interacted() {}
        signal quickAddRequested(string day)
    }
    FloatingWindow {
        id: win
        implicitWidth: 1000; implicitHeight: 700
        color: "#000000"
        Rectangle {
            id: calStage; color: "#000000"; width: 420; height: 412
            P.CardMeetings { x: 20; y: 20; width: 380; height: 372; shelf: fakeShelf; selected: "" }
        }
        Rectangle {
            id: quickStage; color: "transparent"; y: 420; width: 600; height: 262
            Rectangle { anchors.fill: parent; color: "#000000"; bottomLeftRadius: 32; bottomRightRadius: 32; border.width: 1; border.color: "#553a2a" }
            P.QuickAdd { id: qa; x: 20; width: 560; height: 262; service: svc; active: true }
        }
        Rectangle {
            id: compactStage; x: 440; y: 20; width: 520; height: 30; radius: 15; color: "#000000"
            P.Compact { anchors.fill: parent; service: svc; now: Data.nowMs / 1000 }
        }
    }
    Timer {
        interval: 1500; running: true
        onTriggered: {
            qa.open("");
            grabs.start();
        }
    }
    Timer {
        id: grabs; interval: 700
        onTriggered: {
            calStage.grabToImage(r => { r.saveToFile(shell.out + "/calendar-card.png");
                quickStage.grabToImage(q => { q.saveToFile(shell.out + "/quick-add.png");
                    compactStage.grabToImage(c => { c.saveToFile(shell.out + "/compact.png"); Qt.quit(); }); }); });
        }
    }
}
