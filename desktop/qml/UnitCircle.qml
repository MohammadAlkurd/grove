import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: card
    property bool expanded: false
    property bool compact: width < 560
    property real radians: app.angle * Math.PI / 180
    readonly property color orange: app.sine
    readonly property color blue: app.cosine
    function value(n) { return (Math.abs(n) < 0.0001 ? 0 : n).toFixed(3) }
    color: app.surface
    radius: 16
    border.color: app.edge
    implicitHeight: compact ? 452 : Math.min(365, Math.max(244, app.height * 0.342))

    Rectangle {
        anchors.fill: plot
        color: app.inset
        topLeftRadius: 15
        bottomLeftRadius: card.compact ? 0 : 15
        topRightRadius: card.compact ? 15 : 0
    }
    Item {
        id: plot
        x: 1; y: 1
        width: card.compact ? parent.width - 2 : Math.round(parent.width * 0.54)
        height: card.compact ? 228 : parent.height - 2
        readonly property real r: Math.min(width * 0.355, height * 0.371)
        readonly property real px: width / 2 + r * Math.cos(card.radians)
        readonly property real py: height / 2 - r * Math.sin(card.radians)
        Canvas {
            id: diagram
            anchors.fill: parent
            antialiasing: true
            property real angle: card.radians
            property bool dark: app.dark
            onDarkChanged: requestPaint()
            onAngleChanged: requestPaint()
            onPaint: {
                const c = getContext("2d")
                c.reset()
                const r = plot.r, cx = width / 2, cy = height / 2
                const x = plot.px - cx, y = plot.py - cy
                c.translate(cx, cy)
                function line(x1, y1, x2, y2, color, w) {
                    c.beginPath(); c.moveTo(x1,y1); c.lineTo(x2,y2)
                    c.strokeStyle = color; c.lineWidth = w; c.stroke()
                }
                function circle(x, y, radius, fill, edge, w) {
                    c.beginPath(); c.arc(x,y,radius,0,Math.PI*2)
                    c.fillStyle = fill; c.fill()
                    c.strokeStyle = edge; c.lineWidth = w; c.stroke()
                }
                const grid = r / 4
                const gridColor = dark ? "#283731" : "#E4EBE6"
                for (let i = 1; i*grid < Math.max(cx,cy); i++) {
                    for (let s of [-1,1]) {
                        const v = s * i * grid
                        line(v,-cy+9,v,cy-9,gridColor,0.8)
                        line(-cx+9,v,cx-9,v,gridColor,0.8)
                    }
                }
                circle(0,0,r,dark ? "#128BE0BA" : "#09166850",dark ? "#7DAF9B" : "#64887D",1.65)
                const axis = "#8C9C95"
                line(18-cx,0,cx-18,0,axis,1)
                line(0,17-cy,0,cy-17,axis,1)
                for (let s of [-1,1]) {
                    line(cx-23,3*s,cx-18,0,axis,1.2)
                    line(3*s,22-cy,0,17-cy,axis,1.2)
                }
                c.beginPath(); c.moveTo(0,0); c.lineTo(x,0); c.lineTo(x,y)
                c.fillStyle = "rgba(61,147,110,0.105)"; c.fill()
                c.beginPath(); c.moveTo(0,0); c.arc(0,0,r*.26,0,-angle,true)
                c.fillStyle = "rgba(40,127,89,0.18)"; c.fill()
                c.beginPath(); c.arc(0,0,r*.26,0,-angle,true)
                c.lineWidth = 1.6; c.strokeStyle = app.green; c.stroke()
                c.setLineDash([4,4])
                line(0,y,x,y,"#d9987b",1.3)
                c.setLineDash([])
                c.lineCap = "round"
                line(0,0,x,0,card.blue,3.7)
                line(x,0,x,y,card.orange,3.7)
                line(0,0,x,y,app.green,2.5)
                circle(0,0,3,app.green,app.green,1)
                circle(x,y,11,"rgba(27,106,79,0.15)","transparent",0.1)
                circle(x,y,6.4,app.green,app.accentText,2)
            }
        }
        Repeater {
            model: ["−1","1","1","−1","x","y"]
            Txt {
                required property int index
                required property string modelData
                text: modelData
                font.family: app.serif
                font.italic: index > 3
                size: index > 3 ? 16 : 12
                color: app.muted
                x: [plot.width/2-plot.r-width-4,plot.width/2+plot.r+4,plot.width/2-14,plot.width/2-19,plot.width-28,plot.width/2+9][index]
                y: [plot.height/2+4,plot.height/2+4,plot.height/2-plot.r-height-1,plot.height/2+plot.r+1,plot.height/2+3,10][index]
            }
        }
        Txt {
            text: "θ"; font.family: app.serif; font.italic: true
            size: 16; color: app.green
            x: plot.width/2 + plot.r * .39 * Math.cos(card.radians/2) - width/2
            y: plot.height/2 - plot.r * .39 * Math.sin(card.radians/2) - height/2
            visible: app.angle >= 32 && Math.abs(app.angle-180) > 12
        }
        Txt {
            text: "P"; font.family: app.serif; font.italic: true; weight: Font.DemiBold
            size: 16; color: app.green
            x: plot.px + (Math.cos(card.radians) >= 0 ? 10 : -22)
            y: plot.py + (Math.sin(card.radians) >= 0 ? -19 : 1)
        }
        MouseArea {
            anchors.fill: parent
            cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
            function movePoint(mx,my) {
                const a = Math.atan2(height/2-my, mx-width/2) * 180 / Math.PI
                app.angle = Math.round((360 + a) % 360)
            }
            onPressed: mouse => movePoint(mouse.x, mouse.y)
            onPositionChanged: mouse => { if (pressed) movePoint(mouse.x,mouse.y) }
        }
        Btn {
            anchors { left: parent.left; top: parent.top; margins: 9 }
            symbol: expanded ? "minimize-2" : "maximize-2"
            iconSize: 15; height: 29; width: 29
            ink: app.muted
            tip: expanded ? "Close diagram" : "Expand diagram"
            onClicked: app.dialog = expanded ? "" : "diagram"
        }
    }
    ColumnLayout {
        x: card.compact ? 22 : plot.width + 26
        width: card.width - x - (card.compact ? 22 : 26)
        y: card.compact ? plot.height + (card.height - plot.height - height)/2 : (card.height - height)/2
        spacing: card.compact ? 8 : 15
        RowLayout {
            Layout.fillWidth: true
            Txt { text: "Angle θ"; size: 15; weight: Font.DemiBold; Layout.fillWidth: true }
            Txt { text: app.angle + "°"; size: 25; color: app.green; weight: Font.DemiBold }
            Btn { symbol: "rotate-ccw"; tip: "Reset angle"; ink: app.muted; iconSize: 15; implicitWidth: 26; implicitHeight: 26; onClicked: app.angle = 60 }
        }
        ColumnLayout {
            spacing: 1
            Slider {
                id: slider
                objectName: "angleSlider"
                Layout.fillWidth: true
                from: 0; to: 360; stepSize: 1; value: app.angle
                onMoved: app.angle = value
                padding: 0; implicitHeight: 24
                Accessible.name: "Angle in degrees"
                background: Rectangle {
                    y: 10; height: 5; radius: 3; width: slider.width; color: app.edge
                    Rectangle { width: slider.handle.x+8; height: parent.height; radius: 3; color: app.green }
                }
                handle: Rectangle {
                    x: slider.visualPosition * (slider.availableWidth-width); y: 3
                    width: 18; height: 18; radius: 9; color: app.green
                    border.color: app.surface; border.width: 2
                }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
            }
            Item {
                Layout.fillWidth: true
                implicitHeight: 21
                Repeater {
                    model: [0,90,180,270,360]
                    Btn {
                        required property int modelData
                        text: modelData + "°"; size: 12; ink: app.muted
                        pad: 3; height: 21
                        x: (parent.width - 18) * modelData / 360 + 9 - width/2
                        onClicked: app.angle = modelData
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: app.line }
        Repeater {
            model: 2
            RowLayout {
                required property int index
                Layout.fillWidth: true; spacing: 9
                Rectangle { implicitWidth: 9; implicitHeight: 9; radius: 5; color: index ? card.orange : card.blue }
                Txt { text: index ? "sin θ" : "cos θ"; font.family: app.serif; size: 18; weight: Font.Medium }
                Txt { text: index ? "(y)" : "(x)"; color: app.muted; size: 14; Layout.fillWidth: true }
                Txt {
                    text: card.value(index ? Math.sin(card.radians) : Math.cos(card.radians))
                    size: 17; weight: Font.DemiBold
                    color: index ? card.orange : card.blue
                }
            }
        }
    }
}
