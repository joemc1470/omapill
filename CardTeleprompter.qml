import QtQuick
import QtQuick.Controls as C
import QtQuick.Dialogs
import Quickshell.Io

// Teleprompter setup: paste or load a script, set the pace, start.
Card {
    id: card
    title: "Teleprompter"
    icon: "subtitles"
    property var shelf: null
    readonly property var service: shelf ? shelf.service : null
    readonly property var settings: service ? service.settings : ({})
    readonly property int wpm: settings.teleprompterWpm || 140
    property bool draftDirty: false
    property bool syncingText: false
    function syncSavedText() {
        if (!area) return;
        const saved = settings.teleprompterText || "";
        if (area.text.slice(0, 50000) === saved) draftDirty = false;
        syncingText = true;
        if (!draftDirty) area.text = saved;
        syncingText = false;
    }
    onSettingsChanged: syncSavedText()
    Component.onCompleted: syncSavedText()
    function save() { if (service && area.text !== (settings.teleprompterText || "")) service.setting("teleprompterText", area.text.slice(0, 50000)); }
    extras: [
        IconButton { icon: "file_open"; size: 26; iconSize: 16; Accessible.name: "Load text file"; onClicked: { card.shelf.interacted(); picker.open(); } }
    ]
    FileDialog {
        id: picker
        title: "Load a script"
        nameFilters: ["Text (*.txt *.md)", "All files (*)"]
        onAccepted: loader.path = selectedFile.toString().replace(/^file:\/\//, "")
    }
    FileView {
        id: loader
        blockLoading: false
        onLoaded: { card.draftDirty = true; area.text = loader.text().slice(0, 50000); card.save(); }
    }
    Timer { id: saveLater; interval: 900; onTriggered: card.save() }
    Column {
        anchors.fill: parent
        spacing: 8
        C.ScrollView {
            width: parent.width; height: parent.height - 34
            clip: true
            C.TextArea {
                id: area
                placeholderText: "Paste your script here…"
                placeholderTextColor: "#636366"
                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                color: "#f5f5f7"; font.family: "Noto Sans"; font.pixelSize: 11
                selectByMouse: true
                padding: 8
                background: Rectangle { color: "#0d0d0e"; radius: 10; border.color: area.activeFocus ? "#30d158" : "#1e1e21" }
                onTextChanged: if (!card.syncingText && activeFocus) { card.draftDirty = true; saveLater.restart(); card.shelf.interacted(); }
                onActiveFocusChanged: if (!activeFocus) card.save()
            }
        }
        Row {
            width: parent.width; height: 26; spacing: 4
            IconButton { icon: "remove"; size: 26; iconSize: 15; fill: "#2c2c2e"; onClicked: card.service.setting("teleprompterWpm", Math.max(60, card.wpm - 10)) }
            IslandText { width: 62; height: 26; horizontalAlignment: Text.AlignHCenter; text: card.wpm + " wpm"; font.pixelSize: 11; font.features: ({"tnum": 1}) }
            IconButton { icon: "add"; size: 26; iconSize: 15; fill: "#2c2c2e"; onClicked: card.service.setting("teleprompterWpm", Math.min(400, card.wpm + 10)) }
            Item { width: parent.width - 26 * 2 - 62 - startBtn.width - 16; height: 1 }
            PillButton { id: startBtn; text: "▶  Start"; primary: true; enabled: area.text.trim().length > 0; onClicked: { card.save(); card.shelf.prompterRequested(); } }
        }
    }
}
