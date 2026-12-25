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
        Rectangle {
            id: field
            width: Math.max(s.compact ? 34 : 42, input.contentWidth + 14)
            height: s.box
            radius: 8
            color: input.activeFocus ? app.inset : "transparent"
            border.color: input.activeFocus ? app.green : "transparent"
            TextInput {
                id: input
                objectName: "stepperInput"
                anchors.fill: parent
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                font.family: app.sans
                font.pixelSize: s.compact ? 13 : 15
                color: app.ink
                selectByMouse: true
                inputMethodHints: Qt.ImhDigitsOnly
                validator: IntValidator { bottom: 0; top: 999999 }
                text: String(s.value)
                onActiveFocusChanged: if (activeFocus) selectAll()
                function commit() {
                    const n = parseInt(text, 10)
                    s.value = isNaN(n) ? s.value : Math.max(s.from, Math.min(s.to, n))
                    text = String(s.value)
                }
                onEditingFinished: commit()
                Connections { target: s; function onValueChanged() { if (!input.activeFocus) input.text = String(s.value) } }
            }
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
