import QtQuick
import Quickshell.Bluetooth

// Bluetooth audio device connected: name + L/R/case (omarchy-pods) or single battery (BlueZ).
Item {
    id: root
    property var device: null
    property var pods: null
    readonly property int preferredWidth: 420
    readonly property int preferredHeight: 76
    readonly property int cornerRadius: 30
    readonly property string name: device ? (device.name || device.deviceName || "Bluetooth device") : (pods?.name || "")
    // AirPods-style levels only when the pods plugin is describing this device (or no device is known).
    readonly property var levels: pods && pods.levels && (!device || String(pods.name || "").toLowerCase().indexOf(String(name).toLowerCase().split(" ")[0]) >= 0) ? pods.levels : []
    function preview() {
        const list = Bluetooth.devices.values || [];
        device = list.find(d => d.connected) || list.find(d => /bud|pod|head|ear/i.test(d.name || "")) || null;
    }
    function iconFor(d) { const i = String(d?.icon || "") + " " + String(d?.name || ""); return /head|bud|pod|ear/i.test(i) ? "earbuds" : (/game|controller|xbox/i.test(i) ? "sports_esports" : "bluetooth"); }

    Rectangle {
        id: iconTile
        x: 22; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: 3
        width: 40; height: 40; radius: 20; color: "#1c1c1e"
        Glyph { anchors.centerIn: parent; text: root.iconFor(root.device); size: 22; color: "#0a84ff" }
    }
    Column {
        anchors.left: iconTile.right; anchors.leftMargin: 12; anchors.verticalCenter: iconTile.verticalCenter
        width: 170
        IslandText { width: parent.width; text: root.name; font.pixelSize: 13; font.weight: Font.DemiBold }
        IslandText { text: root.device && !root.device.connected ? "Paired" : "Connected"; font.pixelSize: 11; color: "#30d158" }
    }
    Row {
        anchors.right: parent.right; anchors.rightMargin: 24; anchors.verticalCenter: iconTile.verticalCenter
        spacing: 14
        Repeater {
            model: root.levels.length ? root.levels : (root.device && root.device.batteryAvailable ? [{name: "", level: Math.round(root.device.battery * 100), charging: false}] : [])
            Column {
                required property var modelData
                spacing: 2
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter; spacing: 3
                    Glyph { text: modelData.charging ? "battery_charging_full" : (modelData.level > 20 ? "battery_5_bar" : "battery_1_bar"); size: 14
                            color: modelData.level > 20 ? "#30d158" : "#ff453a"; anchors.verticalCenter: parent.verticalCenter }
                    IslandText { text: modelData.level + "%"; font.pixelSize: 12; font.weight: Font.DemiBold; font.features: ({"tnum": 1}) }
                }
                IslandText { anchors.horizontalCenter: parent.horizontalCenter; visible: text !== ""; text: modelData.name || ""; font.pixelSize: 10; secondary: true }
            }
        }
    }
}
