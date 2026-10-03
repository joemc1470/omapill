import QtQuick

// Droppy "Focus" timer: Focus/Break, minute ruler, big countdown, play/sound/reset.
Card {
    id: card
    property var shelf: null
    property string cardSize: "m"
    readonly property bool small: cardSize === "s"
    readonly property var service: shelf ? shelf.service : null
    readonly property bool isBreak: service?.focusMode === "break"
    readonly property color tint: isBreak ? "#30d158" : "#ff9f0a"
    readonly property int minValue: 1
    readonly property int maxValue: isBreak ? 60 : 120
    readonly property int setMinutes: service ? (isBreak ? service.breakMinutes : service.focusMinutes) : 25
    property int dragMinutes: -1
    readonly property int shownMinutes: dragMinutes >= 0 ? dragMinutes : setMinutes
    readonly property int step: 7   // px per minute on the ruler
    function clock(s) { s = Math.max(0, Math.round(s)); return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0"); }

    // Small: just a ring with the time left/set, tap to start/pause.
    Item {
        anchors.fill: parent
        visible: card.small
        Rectangle {
            id: ring
            anchors.centerIn: parent
            width: Math.min(parent.width, parent.height) - 8; height: width; radius: width / 2
            color: "transparent"; border.width: 4; border.color: card.tint
            opacity: card.service?.focusRunning ? 1 : 0.5
            IslandText {
                anchors.centerIn: parent
                text: card.clock(card.service ? (card.service.focusStarted ? card.service.focusLeft : card.shownMinutes * 60) : 0)
                font.pixelSize: 14; font.weight: Font.Bold; font.features: ({"tnum": 1}); color: card.tint
            }
        }
        Glyph { anchors.horizontalCenter: ring.horizontalCenter; anchors.bottom: parent.bottom
                text: card.service?.focusRunning ? "pause" : "play_arrow"; size: 16; color: card.tint }
        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { card.service.focusToggle(); card.shelf.interacted(); } }
    }

    Item {
        anchors.fill: parent
        visible: !card.small
        // Focus / Break segmented control
        Row {
            id: seg
            spacing: 4
            Repeater {
                model: [{id: "focus", label: "Focus"}, {id: "break", label: "Break"}]
                Rectangle {
                    required property var modelData
                    readonly property bool on: card.service?.focusMode === modelData.id
                    width: segText.implicitWidth + 20; height: 22; radius: 11
                    color: on ? Qt.rgba(card.tint.r, card.tint.g, card.tint.b, 0.22) : "#2c2c2e"
                    IslandText { id: segText; anchors.centerIn: parent; text: modelData.label; font.pixelSize: 11; font.weight: Font.DemiBold; color: parent.on ? card.tint : "#8e8e93" }
                    MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { card.service.focusSetMode(modelData.id); card.shelf.interacted(); } }
                }
            }
        }
        IslandText { anchors.right: parent.right; anchors.verticalCenter: seg.verticalCenter; text: card.shownMinutes + " min"; secondary: true; font.pixelSize: 10 }

        // Minute ruler: drag it under the fixed centre marker.
        Item {
            id: ruler
            anchors.top: seg.bottom; anchors.topMargin: 10
            width: parent.width; height: 42
            clip: true
            opacity: card.service?.focusStarted ? 0.45 : 1
            readonly property real offset: width / 2 - card.shownMinutes * card.step
            Repeater {
                model: card.maxValue + 1
                Item {
                    required property int index
                    visible: index >= card.minValue
                    x: ruler.offset + index * card.step
                    width: 1; height: ruler.height
                    Rectangle { anchors.bottom: parent.bottom; width: 1; height: parent.parent && index % 5 === 0 ? 14 : 8; color: index % 5 === 0 ? "#8e8e93" : "#48484a" }
                    IslandText {
                        visible: index % 5 === 0
                        anchors.horizontalCenter: parent.horizontalCenter; y: 2
                        text: index; font.pixelSize: 10; font.features: ({"tnum": 1})
                        color: index === card.shownMinutes ? card.tint : "#8e8e93"
                    }
                }
            }
            // Fade edges
            Rectangle { width: 30; height: parent.height; gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: "#121214" } GradientStop { position: 1; color: "transparent" } } }
            Rectangle { anchors.right: parent.right; width: 30; height: parent.height; gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: "transparent" } GradientStop { position: 1; color: "#121214" } } }
            // Centre marker
            Rectangle { x: parent.width / 2 - 1; anchors.bottom: parent.bottom; width: 2; height: 22; radius: 1; color: card.tint }
            Glyph { x: parent.width / 2 - 6; anchors.bottom: parent.bottom; anchors.bottomMargin: 19; text: "arrow_drop_down"; size: 12; color: card.tint; width: 12 }
            MouseArea {
                anchors.fill: parent
                enabled: !card.service?.focusStarted
                cursorShape: Qt.SizeHorCursor
                property real startX: 0
                property int startValue: 0
                onPressed: mouse => { startX = mouse.x; startValue = card.setMinutes; card.dragMinutes = startValue; card.shelf.interacted(); }
                onPositionChanged: mouse => card.dragMinutes = Math.max(card.minValue, Math.min(card.maxValue, Math.round(startValue - (mouse.x - startX) / card.step)))
                onReleased: {
                    const v = card.dragMinutes; card.dragMinutes = -1;
                    if (v > 0 && v !== card.setMinutes) card.service.setting(card.isBreak ? "breakMinutes" : "focusMinutes", v);
                }
                onWheel: wheel => {
                    const v = Math.max(card.minValue, Math.min(card.maxValue, card.setMinutes + (wheel.angleDelta.y > 0 ? 1 : -1)));
                    if (v !== card.setMinutes) card.service.setting(card.isBreak ? "breakMinutes" : "focusMinutes", v);
                }
            }
        }

        // Controls + countdown
        Row {
            anchors.bottom: parent.bottom
            spacing: 6
            IconButton { icon: card.service?.focusRunning ? "pause" : "play_arrow"; size: 34; iconSize: 22; fill: Qt.rgba(card.tint.r, card.tint.g, card.tint.b, 0.25); tint: card.tint
                         onClicked: { card.service.focusToggle(); card.shelf.interacted(); } }
            IconButton { icon: card.service?.focusSound !== false ? "volume_up" : "volume_off"; size: 34; iconSize: 18; fill: "#2c2c2e"; tint: "#d1d1d6"
                         onClicked: { card.service.setting("focusSound", !(card.service.focusSound)); card.shelf.interacted(); } }
            IconButton { icon: "restart_alt"; size: 34; iconSize: 18; fill: "#2c2c2e"; tint: "#d1d1d6"; onClicked: { card.service.focusReset(); card.shelf.interacted(); } }
        }
        IslandText {
            anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.bottomMargin: -4
            text: card.clock(card.service ? (card.service.focusStarted ? card.service.focusLeft : card.shownMinutes * 60) : 0)
            font.pixelSize: 30; font.weight: Font.Bold; font.features: ({"tnum": 1})
            color: card.tint
        }
    }
}
