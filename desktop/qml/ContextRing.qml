import QtQuick
import QtQuick.Controls.Basic

// Small ring showing how much of the model's context window the last turn
// filled — a testing aid, visible only where the window is actually known
// (the harness sets num_ctx for local models; cloud context sizes vary by
// deployment and are not shown).
Canvas {
    id: ring
    readonly property var usage: app.lastUsage || ({})
    readonly property int window: usage.num_ctx || 0
    readonly property int used: usage.prompt_eval_count || 0
    readonly property real fraction: window > 0 ? Math.min(1, used / window) : 0
    readonly property color tone: fraction < 0.6 ? app.green : fraction < 0.85 ? "#CD8A39" : "#C4554D"
    visible: !app.memoryActive && window > 0
    implicitWidth: 17
    implicitHeight: 17
    width: 17
    height: 17
    // colors come from the theme — repaint when it flips
    property bool darkWatch: app.dark
    onDarkWatchChanged: requestPaint()
    onFractionChanged: requestPaint()
    onVisibleChanged: requestPaint()
    Component.onCompleted: requestPaint()
    onPaint: {
        const ctx = getContext("2d")
        ctx.clearRect(0, 0, width, height)
        const c = width / 2
        const r = c - 1.8
        ctx.lineWidth = 2.4
        ctx.lineCap = "round"
        ctx.strokeStyle = app.line
        ctx.beginPath()
        ctx.arc(c, c, r, 0, Math.PI * 2)
        ctx.stroke()
        if (fraction > 0.005) {
            ctx.strokeStyle = tone
            ctx.beginPath()
            ctx.arc(c, c, r, -Math.PI / 2, -Math.PI / 2 + fraction * Math.PI * 2)
            ctx.stroke()
        }
    }
    function fmt(n) {
        return n.toLocaleString(Qt.locale(), "f", 0)
    }
    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    ToolTip.visible: hover.hovered
    ToolTip.delay: 400
    ToolTip.text: "Last turn used " + fmt(used) + " of " + fmt(window) + " context tokens (" + Math.round(fraction * 100) + "%)"
}
