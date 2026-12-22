import QtQuick
import QtQuick.Controls.Basic

Item {
    id: selector
    required property real available
    readonly property bool compact: choices.implicitWidth + 6 > available
    implicitWidth: compact ? dropdown.implicitWidth : choices.implicitWidth + 6
    implicitHeight: 37

    Rectangle {
        anchors.fill: parent
        visible: !selector.compact
        radius: 11; color: app.dark ? app.inset : "#F2F4F1"
        Row {
            id: choices
            anchors.centerIn: parent
            spacing: 3
            Repeater {
                model: app.modes
                Btn {
                    required property var modelData
                    readonly property bool selected: app.mode.key === modelData.key
                    objectName: "mode-" + modelData.key
                    text: modelData.label; symbol: modelData.icon; tip: modelData.tip
                    size: 13; iconSize: 16; weight: Font.DemiBold; pad: 12; height: 31; gap: 6
                    ink: selected ? app.green : app.muted
                    fill: selected ? app.surface : "transparent"
                    outline: selected ? app.line : "transparent"
                    onClicked: app.updateChat({mode: modelData.key})
                }
            }
        }
    }
    Btn {
        id: dropdown
        visible: selector.compact
        symbol: app.mode.icon; text: app.mode.label; trailing: "chevron-down"
        pad: 10; gap: 6; ink: app.green; fill: app.mint; size: 13
        onClicked: options.open()
        Popup {
            id: options
            y: -height - 5
            padding: 5
            background: Rectangle { radius: 12; color: app.surface; border.color: app.edge }
            contentItem: Column {
                Repeater {
                    model: app.modes
                    Btn {
                        required property var modelData
                        width: 163; start: true
                        symbol: modelData.icon; text: modelData.label; tip: modelData.tip
                        trailing: app.mode.key === modelData.key ? "check" : ""
                        onClicked: {
                            app.updateChat({mode: modelData.key})
                            options.close()
                        }
                    }
                }
            }
        }
    }
}
