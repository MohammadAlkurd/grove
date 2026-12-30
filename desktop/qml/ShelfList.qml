import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The shelf's list mode: the drop zone, the library picker and the chat's documents.
ColumnLayout {
    required property CourseShelf shelf
    visible: shelf.mode === "list"
    Layout.fillWidth: true
    Layout.fillHeight: true
    spacing: 10

    // dashed drop-zone card: the single obvious way to add material
    Rectangle {
        objectName: "shelfDropZone"
        Layout.fillWidth: true
        height: shelf.items().length === 0 ? 120 : 84
        radius: 12
        color: shelf.dragHover ? app.hover : app.inset
        border.color: "transparent"
        Canvas {
            anchors.fill: parent
            onPaint: {
                const ctx = getContext("2d")
                ctx.reset()
                ctx.setLineDash([5, 4])
                ctx.strokeStyle = shelf.dragHover ? app.green : app.line
                ctx.lineWidth = shelf.dragHover ? 2 : 1.4
                const r = 12, x = 1, y = 1, w = width - 2, h = height - 2
                ctx.beginPath()
                ctx.moveTo(x + r, y)
                ctx.lineTo(x + w - r, y)
                ctx.arcTo(x + w, y, x + w, y + r, r)
                ctx.lineTo(x + w, y + h - r)
                ctx.arcTo(x + w, y + h, x + w - r, y + h, r)
                ctx.lineTo(x + r, y + h)
                ctx.arcTo(x, y + h, x, y + h - r, r)
                ctx.lineTo(x, y + r)
                ctx.arcTo(x, y, x + r, y, r)
                ctx.closePath()
                ctx.stroke()
            }
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
            Connections {
                target: shelf
                function onDragHoverChanged() { dashCanvas.requestPaint() }
            }
            id: dashCanvas
        }
        Column {
            anchors.centerIn: parent
            spacing: 8
            Txt {
                anchors.horizontalCenter: parent.horizontalCenter
                text: shelf.dragHover ? "Drop to add" : "Drop PDFs or text files, or choose files"
                size: 12; color: app.muted
            }
            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: 8
                Btn {
                    objectName: "shelfAdd"
                    text: "Add files"; symbol: "plus"; size: 12; height: 30
                    ink: app.accentText; fill: app.green; over: app.pressedGreen
                    tip: "Add a PDF or text file from disk"
                    onClicked: shelf.pickFiles()
                }
                Btn {
                    objectName: "shelfLibraryToggle"
                    text: "From library"; size: 12; height: 30; ink: app.ink; outline: app.line
                    tip: "Add a file already in the Library"
                    onClicked: shelf.toggleLibrary()
                }
            }
        }
    }

    // inline 'From library' chooser: one click adds
    Rectangle {
        visible: shelf.libraryOpen
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(libraryCol.height + 12, 200)
        radius: 10
        color: app.surface
        border.color: app.line
        clip: true
        Flickable {
            anchors { fill: parent; margins: 6 }
            contentHeight: libraryCol.height
            clip: true; boundsBehavior: Flickable.StopAtBounds
            Column {
                id: libraryCol
                width: parent.width
                spacing: 2
                Txt {
                    visible: shelf.libraryChoices.length === 0
                    text: shelf.libraryHadAny ? "Everything bookish is already here." : "No PDFs or text files in the Library yet."
                    size: 12; color: app.muted; bottomPadding: 4
                }
                Repeater {
                    model: shelf.libraryOpen ? shelf.libraryChoices : []
                    delegate: Rectangle {
                        id: libRow
                        required property var modelData
                        width: libraryCol.width; height: 34; radius: 8
                        color: libHover.hovered ? app.hover : "transparent"
                        HoverHandler { id: libHover }
                        Row {
                            anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                            spacing: 8
                            Glyph {
                                name: libRow.modelData.kind === "PDFs" || libRow.modelData.kind === "Created" ? "book-open" : "file-text"
                                tint: app.muted; anchors.verticalCenter: parent.verticalCenter
                            }
                            Txt {
                                text: libRow.modelData.name; size: 12
                                width: parent.width - 60; elide: Text.ElideRight
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            Btn {
                                objectName: "shelfLibraryAdd"
                                symbol: "plus"; iconSize: 13; ink: app.green; width: 26; height: 26
                                anchors.verticalCenter: parent.verticalCenter
                                tip: "Add to course material"
                                onClicked: {
                                    shelf.addPath(libRow.modelData.path)
                                    shelf.libraryOpen = false
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // empty state: centered, quiet
    Column {
        visible: shelf.items().length === 0
        opacity: shelf.libraryOpen ? 0 : 1  // keeps its space; the library list sits above it
        Layout.fillWidth: true
        Layout.fillHeight: true
        spacing: 8
        Item { Layout.fillWidth: false; height: 30 }
        Glyph { name: "book-open"; size: 30; tint: app.muted; anchors.horizontalCenter: parent.horizontalCenter }
        Txt {
            anchors.horizontalCenter: parent.horizontalCenter
            text: "Temporary books and notes for this chat."
            size: 13; color: app.muted
        }
    }

    // item cards
    Flickable {
        visible: shelf.items().length > 0
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentHeight: itemCol.height
        clip: true; boundsBehavior: Flickable.StopAtBounds
        Column {
            id: itemCol
            width: parent.width
            spacing: 6
            Repeater {
                model: shelf.items()
                delegate: Rectangle {
                    id: shelfRow
                    required property var modelData
                    required property int index
                    width: itemCol.width; height: 56; radius: 10
                    color: rowHover.hovered ? app.hover : app.inset
                    border.color: app.line
                    // HoverHandler is not stolen by the action buttons' MouseAreas,
                    // so the actions never flicker while moving onto them
                    HoverHandler { id: rowHover }
                    Row {
                        anchors { fill: parent; leftMargin: 10; rightMargin: 10 }
                        spacing: 10
                        Rectangle {
                            width: 38; height: 38; radius: 8
                            anchors.verticalCenter: parent.verticalCenter
                            color: app.dark ? "#23362C" : "#E3EEE5"
                            Glyph {
                                anchors.centerIn: parent
                                name: shelfRow.modelData.kind === "text" ? "file-text"
                                      : shelfRow.modelData.kind === "image" ? "scan-text" : "book-open"
                                size: 18; tint: app.green
                            }
                        }
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - 38 - actions.width - 34
                            spacing: 2
                            Txt {
                                width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                                text: shelfRow.modelData.title || "document"; size: 13; weight: Font.DemiBold
                            }
                            Txt {
                                textFormat: Text.PlainText
                                property bool missing: !!shelfRow.modelData.temporary
                                    && (typeof localChat !== "undefined") && !localChat.tempFileExists(shelfRow.modelData.path)
                                text: missing ? "File missing"
                                      : (shelfRow.modelData.kind === "text" ? "Text"
                                         : shelfRow.modelData.kind === "image" ? "Image" : "PDF")
                                      + (shelfRow.modelData.kind === "image" ? "" : " · " + (shelfRow.modelData.count || 0) + " pages")
                                      + (shelfRow.modelData.temporary ? (shelfRow.modelData.saved ? " · Saved" : " · Temporary") : "")
                                      + (shelfRow.modelData.lastPage ? " · Last viewed p." + shelfRow.modelData.lastPage : "")
                                size: 11
                                color: missing ? app.sine : app.muted
                            }
                        }
                        Row {
                            id: actions
                            // reserved per visible button: the meta column never jumps on hover
                            width: shelfRow.modelData.temporary ? 112 : 86
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            visible: rowHover.hovered
                            Btn {
                                objectName: "shelfItemOpen"
                                symbol: "chevron-right"; iconSize: 14; ink: app.muted; width: 26; height: 28
                                tip: "Open"
                                onClicked: shelf.openReader(shelfRow.modelData)
                            }
                            Btn {
                                objectName: "shelfItemSaveToLibrary"
                                visible: !!shelfRow.modelData.temporary && !shelfRow.modelData.saved
                                symbol: "archive"; iconSize: 13; ink: app.green; width: 26; height: 28
                                tip: "Save to Library"
                                onClicked: shelf.saveTemp(shelfRow.modelData)
                            }
                            Btn {
                                objectName: "shelfItemDownload"
                                visible: !!shelfRow.modelData.temporary
                                symbol: "download"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                tip: "Download"
                                onClicked: shelf.downloadTemp(shelfRow.modelData)
                            }
                            Btn {
                                objectName: "shelfItemDiscard"
                                visible: !!shelfRow.modelData.temporary
                                symbol: "trash-2"; iconSize: 13; ink: app.sine; width: 26; height: 28
                                tip: "Discard"
                                onClicked: shelf.discardTemp(shelfRow.modelData)
                            }
                            Btn {
                                objectName: "shelfItemSave"
                                visible: !shelfRow.modelData.temporary
                                symbol: "bookmark"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                tip: "Link to memory"
                                onClicked: {
                                    shelf.openReader(shelfRow.modelData)
                                    shelf.linkHere()
                                }
                            }
                            Btn {
                                objectName: "shelfItemRemove"
                                visible: !shelfRow.modelData.temporary
                                symbol: "x"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                tip: "Remove from course material"
                                onClicked: shelf.removeItem(shelfRow.modelData.id)
                            }
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        onClicked: shelf.openReader(shelfRow.modelData)
                    }
                }
            }
        }
    }
}
