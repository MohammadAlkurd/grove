import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

AbstractButton {
    id: b
    property string symbol
    property string trailing
    property string hint
    property string tip
    property int iconSize: 18
    property int size: 14
    property int weight: Font.Medium
    property int curve: 9
    property int pad: text ? 12 : 0
    property int endPad: -1
    property int gap: 9
    property bool start: false
    property color ink: app.ink
    property color fill: "transparent"
    property color over: app.hover
    property color outline: "transparent"
    implicitHeight: 36
    implicitWidth: text ? group.implicitWidth + 2 * pad : implicitHeight
    opacity: enabled ? 1 : 0.47
    hoverEnabled: true
    Accessible.name: text || tip
    ToolTip.visible: hovered && tip !== "" && !pressed
    ToolTip.delay: 550
    ToolTip.text: tip
    background: Rectangle {
        radius: b.curve
        border.color: b.visualFocus ? app.green : b.outline
        color: b.down ? Qt.darker(b.over, 1.04) : b.hovered ? b.over : b.fill
        Behavior on color { ColorAnimation { duration: 110 } }
    }
    contentItem: Item {
        RowLayout {
            id: group
            anchors.verticalCenter: parent.verticalCenter
            x: b.start ? b.pad : (parent.width - width) / 2
            width: b.start ? parent.width - b.pad - (b.endPad >= 0 ? b.endPad : b.pad) : implicitWidth
            spacing: b.gap
            Glyph { visible: !!b.symbol; name: b.symbol; tint: b.ink; size: b.iconSize }
            Txt {
                visible: !!b.text
                textFormat: Text.PlainText
                Layout.fillWidth: b.start
                elide: Text.ElideRight
                text: b.text
                color: b.ink
                size: b.size
                weight: b.weight
            }
            Txt { visible: !!b.hint; text: b.hint; size: 12; color: b.ink; opacity: 0.7 }
            Glyph { visible: !!b.trailing; name: b.trailing; tint: b.ink; size: 15 }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
