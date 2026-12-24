import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs

Rectangle {
    id: block
    objectName: "codeBlock"
    required property string code
    required property string lang
    width: parent.width
    readonly property real naturalHeight: body.implicitHeight + 18
    readonly property real collapsedMax: Math.min(340, app.height * 0.38)
    readonly property bool overflowing: naturalHeight > collapsedMax + 2
    property bool expanded: false
    height: head.height + bodyFrame.height + 2
    radius: 10
    color: app.inset
    border.color: app.line
    clip: true

    function copyBody() {
        copyBuffer.selectAll()
        copyBuffer.copy()
        copyBuffer.deselect()
        app.toast("Code copied")
    }

    TextEdit { id: copyBuffer; visible: false; textFormat: TextEdit.PlainText; text: block.code }

    FileDialog {
        id: saver
        title: "Save code as text"
        fileMode: FileDialog.SaveFile
        defaultSuffix: "txt"
        nameFilters: ["Text files (*.txt)"]
        onAccepted: {
            if (typeof localChat !== "undefined" && localChat.saveCode(selectedFile, block.code))
                app.toast("Code saved")
            else app.toast("Could not save file")
        }
    }

    Rectangle {
        id: head
        x: 1; y: 1; width: parent.width - 2; height: 32
        color: app.hover; radius: 9
        Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 10; color: parent.color }
        Txt {
            x: 12; height: parent.height
            text: block.lang || "code"
            size: 12; color: app.muted; weight: Font.DemiBold; textFormat: Text.PlainText
        }
        Row {
            anchors { right: parent.right; rightMargin: 4; verticalCenter: parent.verticalCenter }
            spacing: 2
            Btn {
                objectName: "expandCode"
                visible: block.overflowing
                text: block.expanded ? "Collapse" : "Expand"
                size: 12; height: 26; pad: 8; ink: app.green
                onClicked: block.expanded = !block.expanded
            }
            Btn {
                objectName: "copyCode"
                symbol: "copy"; tip: "Copy code"; ink: app.muted
                height: 26; width: 26; iconSize: 14
                onClicked: block.copyBody()
            }
            Btn {
                objectName: "saveCode"
                symbol: "file-up"; tip: "Save as .txt"; ink: app.muted
                height: 26; width: 26; iconSize: 14
                visible: typeof localChat !== "undefined"
                onClicked: saver.open()
            }
        }
    }
    Item {
        id: bodyFrame
        y: head.height + 1
        width: parent.width - 2
        height: block.expanded || !block.overflowing ? block.naturalHeight : block.collapsedMax
        Flickable {
            id: flick
            anchors { fill: parent; margins: 8 }
            clip: true
            acceptedButtons: Qt.NoButton
            // never interactive: a wheel over the code scrolls the chat — a
            // scroll trap inside the conversation is worse. The scrollbars
            // still drag, and text selection scrolls.
            contentWidth: body.implicitWidth + 2
            contentHeight: body.implicitHeight + 2
            flickableDirection: Flickable.HorizontalFlick
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.horizontal: ScrollBar { height: 6 }
            ScrollBar.vertical: ScrollBar { width: 6 }
            TextEdit {
                id: body
                objectName: "codeBody"
                readOnly: true
                selectByMouse: true
                wrapMode: TextEdit.NoWrap
                textFormat: TextEdit.PlainText
                font.family: "monospace"
                font.pixelSize: 13
                color: app.ink
                text: block.code
            }
        }
    }
}
