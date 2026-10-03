import QtQuick
import QtQuick.Controls as C

// Agents: focus agent windows, Claude/Codex usage limits. (Approvals have their own card.)
Card {
    id: card
    title: "Agents"
    icon: "smart_toy"
    property var shelf: null
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    extras: [
        IconButton { icon: "refresh"; size: 26; iconSize: 16; Accessible.name: "Refresh usage"; onClicked: card.shelf.act("usage.refresh") }
    ]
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
            spacing: 6
            IslandText { width: parent.width; text: (card.snapshot.approvals || []).length ? "Approvals waiting — see the red card." : "No approvals waiting. Allow once answers only the shown request."; font.pixelSize: 10; secondary: true }
            Repeater {
                model: card.snapshot.agentWindows || []
                Rectangle {
                    required property var modelData
                    width: col.width; height: 28; radius: 9
                    color: agentMouse.containsMouse ? "#1f1f22" : "#18181a"
                    Glyph { id: agIcon; x: 8; anchors.verticalCenter: parent.verticalCenter; text: "terminal"; size: 15; color: "#bf5af2" }
                    IslandText { anchors.left: agIcon.right; anchors.leftMargin: 6; anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                                 text: modelData.provider + " · " + modelData.title; font.pixelSize: 11 }
                    MouseArea { id: agentMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                onClicked: { card.shelf.act("agent.focus", {id: modelData.id}); card.shelf.closeRequested(); } }
                }
            }
            Repeater {
                model: card.snapshot.usage || []
                Column {
                    id: usageRow
                    required property var modelData
                    width: col.width; spacing: 3
                    Row {
                        spacing: 6
                        IslandText { text: usageRow.modelData.provider; font.pixelSize: 12; font.weight: Font.DemiBold }
                        IslandText { text: "· updated " + Qt.formatDateTime(new Date(usageRow.modelData.updated * 1000), "ddd h:mm AP"); font.pixelSize: 10; secondary: true }
                    }
                    IslandText { width: parent.width; visible: !(usageRow.modelData.record.limits || []).length; text: usageRow.modelData.record.usageStatusText || "Limits unavailable"; font.pixelSize: 10; secondary: true }
                    IslandText { width: parent.width; visible: usageRow.modelData.record.hasLocalStats === true; font.pixelSize: 10
                                 text: "Today · " + (usageRow.modelData.record.todayPrompts || 0) + " prompts · " + (usageRow.modelData.record.todayTotalTokens || 0).toLocaleString() + " tokens" }
                    Repeater {
                        model: usageRow.modelData.record.limits || []
                        Column {
                            required property var modelData
                            width: usageRow.width; spacing: 2
                            Item {
                                width: parent.width; height: 14
                                IslandText { anchors.left: parent.left; text: (parent.parent.modelData.label || parent.parent.modelData.title || "Limit"); font.pixelSize: 10 }
                                IslandText { anchors.right: parent.right; font.pixelSize: 10; secondary: true
                                             text: (parent.parent.modelData.percent >= 0 ? Math.round(parent.parent.modelData.percent * 100) + "% used" : "Unavailable") + (parent.parent.modelData.resetsAt ? " · resets " + Qt.formatDateTime(new Date(parent.parent.modelData.resetsAt), "ddd h:mm AP") : "") }
                            }
                            Rectangle {
                                width: parent.width; height: 4; radius: 2; color: "#3a3a3c"
                                readonly property real pct: Math.max(0, Math.min(1, parent.modelData.percent || 0))
                                Rectangle { height: parent.height; radius: 2; width: parent.width * parent.pct; color: parent.pct > 0.85 ? "#ff453a" : (parent.pct > 0.6 ? "#ff9f0a" : "#30d158") }
                            }
                        }
                    }
                }
            }
            PillText { visible: !(card.snapshot.usage || []).length; width: parent.width; text: "Usage is unavailable until Omarchy’s collectors have data."; color: "#8e8e93" }
        }
    }
}
