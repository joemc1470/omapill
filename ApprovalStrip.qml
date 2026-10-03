import QtQuick

// Agent approval as a live activity (NotchView): agent icon, "Needs approval",
// project, one-line request; Allow/Deny appear on hover.
Item {
    id: root
    property var shelfService: null
    property var approvals: []
    property double now: 0
    property bool hovered: false
    readonly property var item: approvals.length ? approvals[0] : null
    readonly property int preferredWidth: 540
    readonly property int preferredHeight: hovered ? 124 : 88
    readonly property int cornerRadius: 30
    property var answered: ({})
    signal detailsRequested()
    signal dismissRequested()
    readonly property string project: item ? (String(item.cwd || "").split("/").filter(x => x).pop() || item.provider) : ""
    readonly property bool claude: !!item && item.provider === "Claude"
    function decide(decision) {
        if (!item || !shelfService) return;
        answered[item.id] = true; answered = Object.assign({}, answered);
        shelfService.command("approval.resolve", {id: item.id, fingerprint: item.fingerprint, decision: decision});
    }

    Rectangle {
        id: badge
        x: 22; y: 12; width: 26; height: 26; radius: 7
        color: root.claude ? "#d97757" : "#f5f5f7"
        Text { anchors.centerIn: parent; visible: root.claude; text: "✻"; color: "white"; font.pixelSize: 18; font.bold: true }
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
        spacing: 1
        IslandText { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: root.project; font.pixelSize: 14; font.weight: Font.Bold }
        IslandText { width: parent.width; horizontalAlignment: Text.AlignHCenter; secondary: true; font.pixelSize: 12
                     text: root.item ? root.item.provider + " needs your permission to use " + root.item.title : "" }
    }
    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 86
        spacing: 8
        opacity: root.hovered ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 140 } }
        PillButton { text: "Allow once"; primary: true; enabled: !!root.item && !root.answered[root.item.id] && root.item.expires > root.now; onClicked: root.decide("allow") }
        PillButton { text: "Deny"; danger: true; enabled: !!root.item && !root.answered[root.item.id]; onClicked: root.decide("deny") }
        PillButton { text: "Details"; onClicked: root.detailsRequested() }
        IslandText { height: 26; text: root.item ? Math.max(0, Math.ceil(root.item.expires - root.now)) + "s" : ""; secondary: true; font.pixelSize: 11; font.features: ({"tnum": 1}) }
    }
    IconButton { anchors.left: parent.left; anchors.leftMargin: 10; y: 86; icon: "close"; size: 24; iconSize: 14; tint: "#8e8e93"
                 opacity: root.hovered ? 1 : 0; visible: opacity > 0; Accessible.name: "Hide until the next request"; onClicked: root.dismissRequested() }
}
