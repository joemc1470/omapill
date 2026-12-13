import QtQuick
import qs.Commons as Commons

// iMessage live activity (from Blip's allowlisted toasts): avatar, sender, preview.
Item {
    id: root
    property var message: null
    readonly property int preferredWidth: 420
    readonly property int preferredHeight: 84
    readonly property int cornerRadius: 34
    signal openRequested(string chat)
    function initials(name) {
        const lead = w => { for (const c of w) if (c.toUpperCase() !== c.toLowerCase() || (c >= "0" && c <= "9")) return c; return ""; };
        const words = String(name || "").trim().split(/\s+/).map(lead).filter(c => c);
        return words.length ? (words[0] + (words.length > 1 ? words[words.length - 1] : "")).toUpperCase() : "?";
    }
    Rectangle {
        id: avatar
        x: 22; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: 3
        width: 46; height: 46; radius: 23; clip: true
        gradient: Gradient { GradientStop { position: 0; color: "#a2a6b0" } GradientStop { position: 1; color: "#6c7079" } }
        IslandText { anchors.centerIn: parent; text: root.initials(root.message?.name); font.pixelSize: 17; font.weight: Font.DemiBold; color: "white"; visible: photo.status !== Image.Ready }
        Image { id: photo; anchors.fill: parent; source: root.message?.avatar || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize: Qt.size(96, 96) }
        Rectangle {   // Messages badge
            anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: -3
            width: 18; height: 18; radius: 9; color: "#30d158"; border.color: "#000000"; border.width: 2
            Glyph { anchors.centerIn: parent; text: "chat_bubble"; size: 10; color: "white" }
        }
    }
    Column {
        anchors.left: avatar.right; anchors.leftMargin: 12
        anchors.right: parent.right; anchors.rightMargin: 24
        anchors.verticalCenter: avatar.verticalCenter
        spacing: 2
        Item {
            width: parent.width; height: 18
            IslandText { anchors.left: parent.left; anchors.right: when.left; anchors.rightMargin: 8; text: root.message?.name || ""; font.pixelSize: 13; font.weight: Font.DemiBold }
            IslandText { id: when; anchors.right: parent.right; text: "iMessage · now"; font.pixelSize: 10; secondary: true }
        }
        Text {
            width: parent.width
            text: root.message?.text || ""
            color: "#d1d1d6"; font.family: Commons.Style.font.family; font.pixelSize: 12
            wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            textFormat: Text.PlainText
        }
    }
    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        onClicked: if (root.message) root.openRequested(root.message.chat)
    }
}
