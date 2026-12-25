import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// One created document: name, page count, Open / Show in folder / Save a copy.
// A file that no longer exists shows "File moved or deleted" and no actions.
Rectangle {
    id: card
    property string fileName: ""
    property string filePath: ""
    property var filePages: null
    property bool exists: true
    property bool savedToLibrary: false

    width: parent ? parent.width : 0
    radius: 12
    color: app.dark ? "#1B2430" : "#EDF1F8"
    border.color: app.dark ? "#2E3E54" : "#CBD9EC"
    height: cardCol.implicitHeight + 18

    FileDialog {
        id: saver
        title: "Download"
        fileMode: FileDialog.SaveFile
        defaultSuffix: "pdf"
        nameFilters: ["PDF files (*.pdf)"]
        currentFile: card.fileName || "document.pdf"
        onAccepted: {
            if (typeof localChat !== "undefined" && localChat.saveFileCopy(card.filePath, selectedFile))
                app.toast("Downloaded")
            else app.toast("Could not download the file")
        }
    }

    Column {
        id: cardCol
        x: 11; y: 9; width: parent.width - 22; spacing: 7
        RowLayout {
            width: parent.width
            Glyph { name: "file-text"; tint: app.ink; size: 16 }
            Txt {
                objectName: "fileCardName"
                text: card.fileName
                weight: Font.DemiBold; size: 13
                elide: Text.ElideMiddle; Layout.fillWidth: true
                textFormat: Text.PlainText
            }
            Txt {
                visible: card.exists && card.filePages > 0
                text: card.filePages + (card.filePages === 1 ? " page" : " pages")
                size: 12; color: app.muted
            }
        }
        Txt {
            visible: !card.exists
            objectName: "fileCardMissing"
            text: "File moved or deleted"
            size: 12; color: app.sine
        }
        Row {
            visible: card.exists
            spacing: 8
            Btn {
                objectName: "fileCardOpen"
                text: "Open"; size: 12; pad: 9; ink: app.accentText; fill: app.green
                onClicked: {
                    if (typeof localChat !== "undefined" && !localChat.openFile(card.filePath))
                        app.toast("Could not open the file")
                }
            }
            Btn {
                objectName: "fileCardFolder"
                text: "Show in folder"; size: 12; pad: 9
                onClicked: {
                    if (typeof localChat !== "undefined" && !localChat.showFileInFolder(card.filePath))
                        app.toast("Could not open the folder")
                }
            }
            Btn {
                objectName: "fileCardSaveToLibrary"
                visible: card.filePath.indexOf("session-files") !== -1 && !card.savedToLibrary
                text: "Save to Library"; size: 12; pad: 9; ink: app.green
                tip: "Keep a permanent copy in the Library"
                onClicked: {
                    if (typeof localChat !== "undefined" && localChat.saveTempToLibrary(card.filePath)) {
                        card.savedToLibrary = true
                        app.toast("Saved to Library.")
                    } else app.toast("Could not save that file.")
                }
            }
            Txt {
                visible: card.savedToLibrary
                text: "Saved"; size: 12; color: app.green
                anchors.verticalCenter: parent.verticalCenter
            }
            Btn {
                objectName: "fileCardDownload"
                text: "Download"; size: 12; pad: 9; symbol: "download"; iconSize: 13; gap: 5
                tip: "Save a copy anywhere on this computer"
                onClicked: saver.open()
            }
        }
    }
}
