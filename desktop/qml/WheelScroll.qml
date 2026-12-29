import QtQuick

// Scrolls the parent flickable by the wheel's whole distance on every event. Flickable's own wheel
// scrolling turns events into a flick speed, so a fast free-spinning wheel moved far less than slow clicks.
WheelHandler {
    required property Flickable flick
    signal scrolled()
    acceptedModifiers: Qt.NoModifier
    acceptedDevices: PointerDevice.AllDevices  // some Wayland mice report as a touchpad, which the default skips
    onWheel: event => {
        scrolled()
        const dy = event.angleDelta.y !== 0 ? event.angleDelta.y / 2 : event.pixelDelta.y
        const maxY = Math.max(0, flick.contentHeight - flick.height)
        flick.contentY = Math.max(0, Math.min(maxY, flick.contentY - dy))
        event.accepted = true
    }
}
