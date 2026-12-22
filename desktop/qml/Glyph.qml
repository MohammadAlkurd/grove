import QtQuick
import QtQuick.Layouts
import "assets/icons/paths.js" as Icons

Image {
    property string name
    property color tint: app.ink
    property real stroke: 1.8
    property int size: 18
    width: size
    height: size
    Layout.preferredWidth: size
    Layout.preferredHeight: size
    sourceSize: Qt.size(size * 2, size * 2)
    mipmap: true
    source: name ? "data:image/svg+xml," + encodeURIComponent(
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="' +
        tint + '" stroke-width="' + stroke + '" stroke-linecap="round" stroke-linejoin="round">' +
        Icons.shapes[name] + '</svg>') : ""
}
