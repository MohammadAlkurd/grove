import QtQuick

// Scrolls the flickable by the wheel's distance on every event. Flickable's own wheel scrolling turns
// events into a flick speed, so a fast free-spinning wheel moved far less than slow clicks.
// Wheel steps glide to their target; a fast spin can run at most 200 px ahead, which caps its speed.
WheelHandler {
    id: wheel
    required property Flickable flick
    signal scrolled()
    property NumberAnimation glide: NumberAnimation {
        target: wheel.flick; property: "contentY"; duration: 180; easing.type: Easing.OutCubic
    }
    acceptedModifiers: Qt.NoModifier
    acceptedDevices: PointerDevice.AllDevices  // some Wayland mice report as a touchpad, which the default skips
    onWheel: event => {
        scrolled()
        const clamp = (v, size, view) => Math.max(0, Math.min(size - view, v))
        // A touchpad swipe has scroll phases and gives its real distance in pixels; a wheel step does not.
        const swipe = event.phase !== Qt.NoScrollPhase || event.angleDelta.x === 0 && event.angleDelta.y === 0
        const d = swipe ? event.pixelDelta : Qt.point(event.angleDelta.x / 2, event.angleDelta.y / 2)
        flick.contentX = clamp(flick.contentX - d.x, flick.contentWidth, flick.width)
        if (swipe) {
            glide.stop()
            flick.contentY = clamp(flick.contentY - d.y, flick.contentHeight, flick.height)
        } else {
            const y = flick.contentY, to = (glide.running ? glide.to : y) - d.y
            glide.to = clamp(Math.max(y - 200, Math.min(y + 200, to)), flick.contentHeight, flick.height)
            glide.restart()
        }
        event.accepted = true
    }
}
