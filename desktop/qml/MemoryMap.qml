import QtQuick

Rectangle {
    id: map
    property int selected: 1
    signal chosen(int index)
    color: app.inset; radius: 13; border.color: app.line
    implicitHeight: 214
    Canvas {
        anchors.fill: parent
        property bool dark: app.dark
        onDarkChanged: requestPaint()
        onPaint: {
            const c = getContext("2d")
            c.reset()
            c.fillStyle = dark ? "#36443E" : "#D5DFD8"
            for (let i=width/2 % 14 + 7; i<width-6; i+=14)
                for (let j=10; j<height-5; j+=14) {
                    c.beginPath(); c.arc(i,j,.85,0,2*Math.PI); c.fill()
                }
            c.strokeStyle = dark ? "#608673" : "#92AC9C"
            c.lineWidth = 1.5
            c.beginPath(); c.moveTo(width/2, height*0.18); c.lineTo(width/2,height*0.5); c.stroke()
            for (let side of [0.25,0.75]) {
                c.beginPath(); c.moveTo(width/2,height*0.5)
                c.bezierCurveTo(width/2,height*0.75,width*side,height*0.56,width*side,height*0.82)
                c.stroke()
            }
        }
    }
    Repeater {
        model: app.topics
        Btn {
            required property int index
            required property var modelData
            property bool active: map.selected === index
            x: Math.round(map.width * [0.5,0.5,0.25,0.75][index] - width/2)
            y: Math.round(map.height * [0.18,0.5,0.82,0.82][index] - height/2)
            text: modelData[0]; size: map.width > 310 ? 15 : 13
            pad: 12; gap: 6; height: map.width > 310 ? 40 : 32; curve: 16
            fill: active ? app.green : app.surface; ink: active ? app.accentText : app.ink
            over: active ? app.pressedGreen : app.mint; outline: active ? app.green : app.edge
            symbol: index === 1 ? "circle-dot" : ""
            iconSize: 15
            onClicked: map.chosen(index)
        }
    }
}
