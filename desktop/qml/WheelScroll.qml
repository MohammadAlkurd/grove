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
        // A touchpad swipe has scroll phases and gives its real distance in pixels; a wheel step does not.
        const swipe = event.phase !== Qt.NoScrollPhase || event.angleDelta.x === 0 && event.angleDelta.y === 0
        const d = swipe ? event.pixelDelta : Qt.point(event.angleDelta.x / 2, event.angleDelta.y / 2)
        flick.contentX = Math.max(0, Math.min(flick.contentWidth - flick.width, flick.contentX - d.x))
        flick.contentY = Math.max(0, Math.min(flick.contentHeight - flick.height, flick.contentY - d.y))
        event.accepted = true
    }
}
