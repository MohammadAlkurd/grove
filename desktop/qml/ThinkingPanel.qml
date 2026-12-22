import QtQuick
import QtQuick.Controls.Basic

Column {
    id: panel
    required property string content
    property string label: ""
    property bool streaming: false
    property bool expanded: false
    visible: content.length > 0
    spacing: 6
    onContentChanged: {
        if (expanded && area.atYEnd)
            Qt.callLater(() => area.contentY = Math.max(0, area.contentHeight - area.height))
    }

    Btn {
        objectName: "toggleThinking"
        text: panel.label ? panel.label : panel.streaming ? "Thinking…" : "Thinking"
        symbol: "brain"; trailing: panel.expanded ? "chevron-down" : "chevron-right"
        size: 13; height: 31; iconSize: 15; gap: 7; pad: 10
        fill: panel.expanded ? app.mint : app.hover
        ink: panel.expanded ? app.green : app.muted
        onClicked: panel.expanded = !panel.expanded
    }
    Rectangle {
        width: parent.width
        visible: panel.expanded
        height: Math.min(body.implicitHeight + 24, 210)
        radius: 10; color: app.inset; border.color: app.line
        Flickable {
            id: area
            objectName: "thinkingStream"
            anchors.fill: parent; anchors.margins: 12
            clip: true
            acceptedButtons: Qt.NoButton
            contentHeight: body.implicitHeight
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { width: 6 }
            TextEdit {
                id: body
                width: area.width - 10
                readOnly: true; selectByMouse: true
                color: app.muted; font.family: app.sans; font.pixelSize: 14
                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                text: panel.expanded ? panel.content : ""
            }
        }
        JumpToEnd {
            objectName: "thinkingJumpEnd"
            viewport: area
            anchors { right: parent.right; bottom: parent.bottom; rightMargin: 20; bottomMargin: 4 }
        }
    }
}
