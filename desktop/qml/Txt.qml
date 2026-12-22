import QtQuick

Text {
    property int size: 14
    property int weight: Font.Normal
    font.family: app.sans
    font.pixelSize: size
    font.weight: weight
    font.variableAxes: ({ "wght": weight, "opsz": size })
    color: app.ink
    verticalAlignment: Text.AlignVCenter
    renderType: Text.QtRendering
}
