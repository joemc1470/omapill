import QtQuick
import QtQuick.Controls as C

// Pending agent approvals. Always on the shelf while any are waiting.
Card {
    id: card
    title: count + " approval" + (count === 1 ? "" : "s") + " waiting"
    icon: "gpp_maybe"
    danger: true
    property var shelf: null
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property double now: shelf ? shelf.now : Date.now() / 1000
    readonly property int count: (snapshot.approvals || []).length
    property var answered: ({})
    function decide(item, decision) {
        answered[item.id] = true; answered = Object.assign({}, answered);
        shelf.act("approval.resolve", {id: item.id, fingerprint: item.fingerprint, decision: decision});
    }
    Connections { target: card.shelf ? card.shelf.service : null; function onErrorChanged() { card.answered = ({}); } }
    Flickable {
        id: flick
        anchors.fill: parent
        contentHeight: col.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        C.ScrollBar.vertical: C.ScrollBar { policy: C.ScrollBar.AsNeeded; width: 4 }
        Column {
            id: col
            width: flick.width - 6
            spacing: 10
            Repeater {
                model: card.snapshot.approvals || []
                Column {
                    id: item
                    required property var modelData
                    width: col.width; spacing: 4
                    IslandText { width: parent.width; text: item.modelData.provider + " · " + item.modelData.title; font.pixelSize: 12; font.weight: Font.DemiBold }
                    IslandText { width: parent.width; text: item.modelData.cwd + " · session " + item.modelData.session; font.pixelSize: 10; secondary: true }
                    C.ScrollView {
                        width: parent.width; height: 58; clip: true
                        C.TextArea {
                            text: item.modelData.details
                            readOnly: true; selectByMouse: true
                            wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                            color: "#f5f5f7"; font.family: "JetBrainsMono Nerd Font"; font.pixelSize: 10
                            padding: 6
                            background: Rectangle { color: "#0d0d0e"; radius: 8 }
                        }
                    }
                    Row {
                        spacing: 6
                        PillButton { text: "Allow once"; primary: true; enabled: !card.answered[item.modelData.id] && item.modelData.expires > card.now; onClicked: card.decide(item.modelData, "allow") }
                        PillButton { text: "Deny"; danger: true; enabled: !card.answered[item.modelData.id]; onClicked: card.decide(item.modelData, "deny") }
                        IslandText { text: Math.max(0, Math.ceil(item.modelData.expires - card.now)) + "s"; font.pixelSize: 10; secondary: true; height: 26; font.features: ({"tnum": 1}) }
                    }
                }
            }
        }
    }
}
