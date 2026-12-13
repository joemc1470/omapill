import QtQuick
import qs.Commons as Commons

// Agent approval live activity: steady height (zero hover jump), always-visible
// Allow | Deny | Jump | Details controls, plus Y / N / D / J / Esc keyboard shortcuts.
Item {
    id: root
    property var shelfService: null
    property var approvals: []
    property double now: 0
    readonly property var item: approvals.length ? approvals[0] : null
    readonly property int preferredWidth: 560
    readonly property int preferredHeight: 126
    readonly property int cornerRadius: 30
    property var answered: ({})
    signal detailsRequested()
    signal dismissRequested()

    readonly property string project: item ? (String(item.cwd || "").split("/").filter(x => x).pop() || item.provider) : ""
    readonly property bool claude: !!item && item.provider === "Claude"
    readonly property bool canAllow: !!item && !answered[item.id] && item.expires > now
    readonly property bool canDeny: !!item && !answered[item.id]

    function decide(decision) {
        if (!item || !shelfService) return;
        if (decision === "allow" && !canAllow) return;
        if (decision === "deny" && !canDeny) return;
        answered[item.id] = true;
        answered = Object.assign({}, answered);
        shelfService.command("approval.resolve", {id: item.id, fingerprint: item.fingerprint, decision: decision});
    }

    function jump() {
        if (!item || !shelfService) return;
        if (item.windowAddr) shelfService.command("window.focus", {address: item.windowAddr});
        else shelfService.command("agent.focus", {id: item.session || item.provider || ""});
    }

    function handleKey(event) {
        if (event.key === Qt.Key_Y) { decide("allow"); return true; }
        if (event.key === Qt.Key_N) { decide("deny"); return true; }
        if (event.key === Qt.Key_D) { detailsRequested(); return true; }
        if (event.key === Qt.Key_J) { jump(); return true; }
        if (event.key === Qt.Key_Escape) { dismissRequested(); return true; }
        return false;
    }

    Keys.onPressed: event => {
        if (handleKey(event)) event.accepted = true;
    }

    Rectangle {
        id: badge
        x: 22; y: 12; width: 26; height: 26; radius: 7
        color: root.claude ? "#d97757" : "#f5f5f7"
        Text {
            anchors.centerIn: parent
            visible: root.claude
            text: "✻"; color: "white"
            font.family: Commons.Style.font.family; font.pixelSize: 18; font.bold: true
            textFormat: Text.PlainText
        }
        Glyph { anchors.centerIn: parent; visible: !root.claude; text: "terminal"; size: 17; color: "#000000" }
    }

    IslandText {
        anchors.right: parent.right; anchors.rightMargin: 24; anchors.verticalCenter: badge.verticalCenter
        text: root.approvals.length > 1 ? "Needs approval · " + root.approvals.length : "Needs approval"
        color: "#ff6fa8"; font.pixelSize: 12; font.weight: Font.DemiBold
    }

    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 36
        width: parent.width - 60
        spacing: 2
        IslandText { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: root.project; font.pixelSize: 14; font.weight: Font.Bold }
        IslandText {
            width: parent.width; horizontalAlignment: Text.AlignHCenter; secondary: true; font.pixelSize: 12
            text: root.item ? root.item.provider + " needs permission: " + root.item.title : ""
        }
    }

    // Always-visible action bar (never hover-gated, zero layout jump).
    Row {
        id: actionRow
        anchors.horizontalCenter: parent.horizontalCenter
        y: 86
        spacing: 8
        PillButton { text: "Allow (Y)"; primary: true; enabled: root.canAllow; onClicked: root.decide("allow") }
        PillButton { text: "Deny (N)"; danger: true; enabled: root.canDeny; onClicked: root.decide("deny") }
        PillButton { text: "Jump"; enabled: !!root.item; onClicked: root.jump() }
        PillButton { text: "Details (D)"; onClicked: root.detailsRequested() }
        IslandText {
            height: 26
            text: root.item ? Math.max(0, Math.ceil(root.item.expires - root.now)) + "s" : ""
            secondary: true; font.pixelSize: 11; font.features: ({"tnum": 1})
        }
    }

    IconButton {
        anchors.left: parent.left; anchors.leftMargin: 10; y: 86
        icon: "close"; size: 24; iconSize: 14; tint: Commons.Color.muted
        Accessible.name: "Dismiss until next request (Esc)"
        onClicked: root.dismissRequested()
    }
}
