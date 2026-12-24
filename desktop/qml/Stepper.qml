import QtQuick
import QtQuick.Controls.Basic

// compact custom stepper matching the design language (replaces grey SpinBox)
Item {
    id: s
    property int value: 1
    property int from: 1
    property int to: 999
    property bool compact: false
    readonly property int box: compact ? 24 : 30
    implicitWidth: minus.width + field.width + plus.width + 8
    implicitHeight: compact ? 28 : 34
    function bump(delta) {
        value = Math.max(from, Math.min(to, value + delta))
    }
    Row {
        spacing: 4
        anchors.fill: parent
        Btn {
            id: minus
            text: "−"
            size: s.compact ? 13 : 15
            curve: 8
            implicitHeight: s.box
            implicitWidth: s.box
            enabled: s.value > s.from
            onClicked: s.bump(-1)
        }
        Txt {
            id: field
            text: s.value
            size: s.compact ? 13 : 15
            horizontalAlignment: Text.AlignHCenter
            width: Math.max(s.compact ? 26 : 30, contentWidth + 10)
            height: s.box
        }
        Btn {
            id: plus
            text: "+"
            size: s.compact ? 13 : 15
            curve: 8
            implicitHeight: s.box
            implicitWidth: s.box
            enabled: s.value < s.to
            onClicked: s.bump(1)
        }
    }
}
