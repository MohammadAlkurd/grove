import QtQuick

// Scrolls the flickable by the wheel's distance on every event. Flickable's own wheel scrolling turns
// events into a flick speed, so a fast free-spinning wheel moved far less than slow clicks.
// Wheel steps glide: each frame covers a share of the distance left, so a fast spin keeps up with the wheel.
WheelHandler {
    id: wheel
    required property Flickable flick
    signal scrolled()
    property real target: 0
    readonly property real maxY: Math.max(0, flick.contentHeight - flick.height)
    property FrameAnimation glide: FrameAnimation {
        onTriggered: {
            wheel.target = Math.min(wheel.target, wheel.maxY)
            const left = wheel.target - wheel.flick.contentY
            if (Math.abs(left) < 0.5) { wheel.flick.contentY = wheel.target; stop(); return }
            wheel.flick.contentY += left * (1 - Math.exp(-frameTime / 0.06))
        }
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
            target = clamp((glide.running ? target : flick.contentY) - d.y, flick.contentHeight, flick.height)
            glide.start()
        }
        event.accepted = true
    }
}
