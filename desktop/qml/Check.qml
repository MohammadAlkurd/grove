import QtQuick
import QtQuick.Controls.Basic

// 18px rounded checkbox, green when checked, app font.
AbstractButton {
    id: c
    property string tip
    property int box: 18
    implicitHeight: Math.max(28, label.implicitHeight + 4)
    implicitWidth: row.implicitWidth
    hoverEnabled: true
    checkable: true
    Accessible.name: text || tip
    ToolTip.visible: hovered && tip !== "" && !pressed
    ToolTip.delay: 550
    ToolTip.text: tip
    contentItem: Row {
        id: row
        spacing: text ? 9 : 0
        Rectangle {
            width: c.box; height: c.box
            anchors.verticalCenter: parent.verticalCenter
            radius: 5
            color: c.checked ? app.green : "transparent"
            border.color: c.checked ? app.green : (c.hovered ? app.muted : app.line)
            border.width: 1.5
            Behavior on color { ColorAnimation { duration: 100 } }
            Glyph {
                visible: c.checked
                name: "check"
                tint: "#ffffff"
                size: 13
                anchors.centerIn: parent
            }
        }
        Txt {
            id: label
            visible: !!c.text
            text: c.text
            size: 14
            color: c.enabled ? app.ink : app.muted
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
