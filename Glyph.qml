import QtQuick

// Material Symbols Rounded ligature icon (e.g. text: "play_arrow").
// Needs the "Material Symbols Rounded" font (Arch: ttf-material-symbols-variable).
// Without it the ligature would render as its name ("skip_previous"), so the
// glyph collapses to nothing instead; `omapill doctor` reports the missing font.
Text {
    property int size: 18
    property bool filled: true
    readonly property bool fontAvailable: Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0
    color: "#f5f5f7"
    font.family: "Material Symbols Rounded"
    font.pixelSize: fontAvailable ? size : 1
    font.variableAxes: ({"FILL": filled ? 1 : 0, "wght": 500, "opsz": 24})
    scale: fontAvailable ? 1 : 0
    textFormat: Text.PlainText
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    renderType: Text.NativeRendering
}
