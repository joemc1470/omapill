import QtQuick
import QtQuick.Controls as C
import qs.Commons
import qs.Commons as Commons

// Unified AI Agent Fleet card: AGY, Claude, Codex, Juno, Izzy with live status dots,
// quota progress bars, fleet-mail unread badge, and 1-click Jump to window.
Card {
    id: card
    title: fleetUnread > 0 ? "Agents · " + fleetUnread + " mail" : "Agents"
    icon: "smart_toy"
    property var shelf: null
    readonly property var snapshot: shelf ? shelf.snapshot : ({})
    readonly property var fleet: snapshot.fleet || ({agents: [], unreadMail: 0, latestMail: null, alertLevel: "none"})
    readonly property var fleetAgents: Array.isArray(fleet.agents) ? fleet.agents : []
    readonly property int fleetUnread: Number(fleet.unreadMail || 0)
    readonly property var latestMail: fleet.latestMail || null

    function stateColor(s) {
        const k = String(s || "").toLowerCase();
        if (k === "running" || k === "active" || k === "working") return "#bf5af2";
        if (k === "approval" || k === "blocked" || k === "error" || k === "urgent" || k === "alert") return "#ff453a";
        if (k === "quota" || k === "waiting") return "#ff9f0a";
        if (k === "ready" || k === "online" || k === "done") return "#30d158";
        return "#636366";
    }

    function jumpTo(agentRow) {
        if (!agentRow || !card.shelf) return;
        if (agentRow.windowAddr) card.shelf.act("window.focus", {address: agentRow.windowAddr});
        else if (agentRow.id) card.shelf.act("agent.focus", {id: agentRow.id});
        else if (agentRow.agent) card.shelf.act("agent.focus", {id: agentRow.agent});
        card.shelf.closeRequested();
    }

    extras: [
        Rectangle {
            visible: card.fleetUnread > 0
            anchors.verticalCenter: parent.verticalCenter
            height: 18; width: mailBadgeText.implicitWidth + 12; radius: 9
            color: Qt.rgba(1, 0.27, 0.23, 0.22); border.width: 1; border.color: "#ff453a"
            IslandText {
                id: mailBadgeText; anchors.centerIn: parent
                text: "✉ " + card.fleetUnread
                font.pixelSize: 9; font.weight: Font.Bold; color: "#ff6961"; font.features: ({"tnum": 1})
            }
        },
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

            // Fleet-mail unread banner
            Rectangle {
                visible: card.fleetUnread > 0 && !!card.latestMail
                width: col.width; height: 32; radius: 9
                color: "#22141a"; border.width: 1; border.color: "#ff453a"
                Row {
                    anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; spacing: 6
                    Glyph { text: "mail"; size: 14; color: "#ff6961"; anchors.verticalCenter: parent.verticalCenter }
                    IslandText {
                        width: parent.width - 24; anchors.verticalCenter: parent.verticalCenter
                        text: card.latestMail ? ((card.latestMail.from || "Fleet") + ": " + (card.latestMail.subject || "")) : ""
                        font.pixelSize: 10; font.weight: Font.DemiBold; color: "#ffd6d6"
                    }
                }
            }

            // Unified v2 AI fleet roster (AGY, Claude, Codex, Juno, Izzy)
            Repeater {
                model: card.fleetAgents
                Rectangle {
                    id: fRow
                    required property var modelData
                    readonly property real qPct: modelData.quotaPct !== null && modelData.quotaPct !== undefined ? Math.max(0, Math.min(100, Number(modelData.quotaPct))) : -1
                    width: col.width
                    height: qPct >= 0 ? 44 : 32
                    radius: 9
                    color: fMouse.containsMouse ? "#1f1f22" : "#18181a"
                    border.width: fRow.activeFocus ? 1 : 0; border.color: Commons.Color.accent
                    activeFocusOnTab: true
                    Accessible.role: Accessible.Button
                    Accessible.name: (modelData.agent || "Agent") + ", " + (modelData.state || "idle")
                    Keys.onReturnPressed: card.jumpTo(fRow.modelData)
                    Keys.onSpacePressed: card.jumpTo(fRow.modelData)

                    Column {
                        anchors.fill: parent; anchors.leftMargin: 8; anchors.rightMargin: 8; anchors.topMargin: 6; anchors.bottomMargin: 5
                        spacing: 4
                        Row {
                            width: parent.width; spacing: 6
                            Rectangle {
                                width: 7; height: 7; radius: 3.5; anchors.verticalCenter: parent.verticalCenter
                                color: card.stateColor(fRow.modelData.state)
                            }
                            IslandText {
                                text: fRow.modelData.agent || "Agent"
                                font.pixelSize: 11; font.weight: Font.DemiBold
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            IslandText {
                                width: parent.width - 108
                                text: fRow.modelData.task || fRow.modelData.state || ""
                                font.pixelSize: 10; secondary: true
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            IslandText {
                                visible: fRow.qPct >= 0
                                text: Math.round(fRow.qPct) + "%"
                                font.pixelSize: 9; font.weight: Font.DemiBold; font.features: ({"tnum": 1})
                                color: fRow.qPct > 85 ? "#ff453a" : (fRow.qPct > 65 ? "#ff9f0a" : "#30d158")
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            Glyph {
                                visible: !!(fRow.modelData.windowAddr)
                                text: "open_in_new"; size: 12; color: Commons.Color.muted
                                anchors.verticalCenter: parent.verticalCenter
                            }
                        }
                        Rectangle {
                            visible: fRow.qPct >= 0
                            width: parent.width; height: 3; radius: 1.5; color: "#2c2c2e"
                            Rectangle {
                                height: parent.height; radius: 1.5
                                width: parent.width * Math.max(0, Math.min(1, fRow.qPct / 100.0))
                                color: fRow.qPct > 85 ? "#ff453a" : (fRow.qPct > 65 ? "#ff9f0a" : "#30d158")
                            }
                        }
                    }

                    MouseArea {
                        id: fMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        onClicked: card.jumpTo(fRow.modelData)
                    }
                }
            }

            // Legacy agentWindows list (when fleet.agents isn't populated yet)
            Repeater {
                model: card.fleetAgents.length ? [] : (card.snapshot.agentWindows || [])
                Rectangle {
                    id: agRow
                    required property var modelData
                    width: col.width; height: 28; radius: 9
                    color: agentMouse.containsMouse ? "#1f1f22" : "#18181a"
                    border.width: agRow.activeFocus ? 1 : 0; border.color: Commons.Color.accent
                    activeFocusOnTab: true
                    Keys.onReturnPressed: { card.shelf.act("agent.focus", {id: agRow.modelData.id}); card.shelf.closeRequested(); }
                    Keys.onSpacePressed: { card.shelf.act("agent.focus", {id: agRow.modelData.id}); card.shelf.closeRequested(); }
                    Glyph { id: agIcon; x: 8; anchors.verticalCenter: parent.verticalCenter; text: "terminal"; size: 15; color: "#bf5af2" }
                    IslandText {
                        anchors.left: agIcon.right; anchors.leftMargin: 6; anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                        text: modelData.provider + " · " + modelData.title; font.pixelSize: 11
                    }
                    MouseArea {
                        id: agentMouse; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        onClicked: { card.shelf.act("agent.focus", {id: modelData.id}); card.shelf.closeRequested(); }
                    }
                }
            }

            // Provider usage & quota bars (Claude, Codex, AGY)
            Repeater {
                model: card.snapshot.usage || []
                Column {
                    id: usageRow
                    required property var modelData
                    width: col.width; spacing: 3
                    Row {
                        spacing: 6
                        IslandText { text: usageRow.modelData.provider; font.pixelSize: 12; font.weight: Font.DemiBold }
                        IslandText {
                            text: "· updated " + new Date(usageRow.modelData.updated * 1000).toLocaleString(Qt.locale(Commons.I18n.formatLocale), "ddd h:mm AP")
                            font.pixelSize: 10; secondary: true
                        }
                    }
                    IslandText { width: parent.width; visible: !(usageRow.modelData.record.limits || []).length; text: usageRow.modelData.record.usageStatusText || "Limits unavailable"; font.pixelSize: 10; secondary: true }
                    IslandText {
                        width: parent.width; visible: usageRow.modelData.record.hasLocalStats === true; font.pixelSize: 10
                        text: "Today · " + (usageRow.modelData.record.todayPrompts || 0) + " prompts · " + (usageRow.modelData.record.todayTotalTokens || 0).toLocaleString() + " tokens"
                    }
                    Repeater {
                        model: usageRow.modelData.record.limits || []
                        Column {
                            required property var modelData
                            width: usageRow.width; spacing: 2
                            Item {
                                width: parent.width; height: 14
                                IslandText { anchors.left: parent.left; text: (parent.parent.modelData.label || parent.parent.modelData.title || "Limit"); font.pixelSize: 10 }
                                IslandText {
                                    anchors.right: parent.right; font.pixelSize: 10; secondary: true
                                    text: (parent.parent.modelData.percent >= 0 ? Math.round(parent.parent.modelData.percent * 100) + "% used" : "Unavailable")
                                        + (parent.parent.modelData.resetsAt ? " · resets " + new Date(parent.parent.modelData.resetsAt).toLocaleString(Qt.locale(Commons.I18n.formatLocale), "ddd h:mm AP") : "")
                                }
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

            PillText {
                visible: !card.fleetAgents.length && !(card.snapshot.usage || []).length
                width: parent.width
                text: "No active fleet agents yet. Approvals and usage collectors appear here automatically."
                color: Commons.Color.muted
            }
        }
    }
}
