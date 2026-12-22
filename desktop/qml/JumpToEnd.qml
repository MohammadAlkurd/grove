import QtQuick

Btn {
    id: jump
    required property Flickable viewport
    signal jumping()
    width: 34
    height: 34
    curve: 17
    symbol: "chevron-down"
    tip: "Scroll to end"
    fill: app.surface
    outline: app.edge
    ink: app.green
    z: 3
    visible: viewport.height > 0 && viewport.contentHeight - viewport.height + viewport.originY - viewport.contentY > 3
    onClicked: {
        jumping()
        viewport.cancelFlick()
        viewport.contentY = viewport.originY + Math.max(0, viewport.contentHeight - viewport.height)
    }
}
