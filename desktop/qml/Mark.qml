import QtQuick

Item {
    id: mark
    property color tint: app.green
    onTintChanged: logo.requestPaint()
    width: 34
    height: width
    Canvas {
        id: logo
        anchors.fill: parent
        onPaint: {
            const c = getContext("2d")
            c.reset()
            c.scale(width/32, height/32)
            c.fillStyle = mark.tint
            for (let i = 0; i < 2; i++) {
                c.save()
                if (i) { c.translate(32, 0); c.scale(-1, 1) }
                c.beginPath()
                c.moveTo(15, 26)
                c.bezierCurveTo(13, 21, 7, 21, 2, 18)
                c.lineTo(2, 11)
                c.bezierCurveTo(11, 14, 15, 16, 15, 26)
                c.fill()
                c.beginPath()
                c.moveTo(15, 30)
                c.bezierCurveTo(11, 27, 4, 28, 1, 25)
                c.lineTo(1, 20)
                c.bezierCurveTo(6, 23, 12, 22, 15, 30)
                c.fill()
                c.restore()
            }
            c.beginPath()
            c.moveTo(16, 1)
            c.bezierCurveTo(22, 8, 20, 11, 16, 16)
            c.bezierCurveTo(12, 11, 10, 8, 16, 1)
            c.fill()
        }
    }
}
