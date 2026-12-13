import QtQuick
import qs.Commons

// NotchView's greeting (opt-in, off by default): a glowing handwritten "hello".
Item {
    id: root
    property color accent: "#9fb4ff"
    readonly property int preferredWidth: 340
    readonly property int preferredHeight: 128
    readonly property int cornerRadius: 34
    readonly property int drawMs: Style.duration(2300)
    readonly property int duration: drawMs + 1300
    property real progress: 0
    // One continuous cursive stroke in a 160x80 box (cubic Bézier segments: [x1,y1,x2,y2,x,y]).
    readonly property var start: [6, 62]
    readonly property var segments: [
        // h
        [22, 50, 38, 22, 34, 10], [30, 0, 18, 18, 17, 40], [16, 52, 15, 62, 15, 70],
        [18, 56, 26, 46, 33, 48], [40, 50, 37, 62, 39, 68], [41, 72, 46, 70, 50, 64],
        // e
        [56, 58, 66, 54, 64, 47], [62, 41, 52, 44, 52, 55], [52, 66, 62, 72, 72, 64],
        // l
        [82, 54, 92, 26, 88, 12], [85, 2, 76, 10, 76, 36], [76, 56, 78, 70, 86, 68], [90, 67, 93, 64, 96, 60],
        // l
        [106, 48, 114, 24, 110, 12], [107, 2, 98, 10, 98, 36], [98, 56, 100, 70, 108, 68], [112, 67, 115, 64, 118, 60],
        // o
        [121, 53, 128, 46, 136, 48], [145, 51, 144, 66, 134, 68], [125, 70, 120, 60, 127, 52],
        [132, 46, 140, 48, 146, 52], [150, 54, 154, 52, 156, 48]
    ]
    readonly property var points: {
        const pts = [start];
        let p0 = start;
        for (const s of segments) {
            for (let i = 1; i <= 14; i++) {
                const t = i / 14, u = 1 - t;
                pts.push([u*u*u*p0[0] + 3*u*u*t*s[0] + 3*u*t*t*s[2] + t*t*t*s[4],
                          u*u*u*p0[1] + 3*u*u*t*s[1] + 3*u*t*t*s[3] + t*t*t*s[5]]);
            }
            p0 = [s[4], s[5]];
        }
        return pts;
    }
    function play() {
        if (drawMs <= 0) { progress = 1; canvas.requestPaint(); return; }
        progress = 0; draw.restart();
    }
    NumberAnimation on progress { id: draw; running: false; from: 0; to: 1; duration: root.drawMs; easing.type: Easing.OutCubic }
    onProgressChanged: canvas.requestPaint()

    Canvas {
        id: canvas
        width: 180 * 1.35; height: 90 * 1.35
        anchors.centerIn: parent
        anchors.verticalCenterOffset: 6
        renderStrategy: Canvas.Cooperative
        onPaint: {
            const ctx = getContext("2d");
            ctx.reset();
            const n = Math.floor(root.points.length * root.progress);
            if (n < 2) return;
            ctx.save();
            ctx.scale(1.35, 1.35);
            ctx.translate(10, 4);
            ctx.lineCap = "round"; ctx.lineJoin = "round";
            ctx.beginPath();
            ctx.moveTo(root.points[0][0], root.points[0][1]);
            for (let i = 1; i < n; i++) ctx.lineTo(root.points[i][0], root.points[i][1]);
            ctx.shadowColor = Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.9);
            ctx.shadowBlur = 16;
            ctx.strokeStyle = Qt.rgba(0.85, 0.9, 1, 0.55);
            ctx.lineWidth = 4.2;
            ctx.stroke();
            ctx.shadowBlur = 6;
            ctx.strokeStyle = "#ffffff";
            ctx.lineWidth = 2.3;
            ctx.stroke();
            ctx.restore();
        }
    }
}
