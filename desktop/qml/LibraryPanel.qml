import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// The library is real files in ~/Documents/Grove — this panel only ever acts
// on paths the bridge validates as inside those folders.
Column {
    id: panel
    spacing: 12

    property var items: []
    property string filter: "All"
    property string query: ""
    property var confirmingRemove: null

    property var filtered: []

    function refresh() {
        if (typeof localChat !== "undefined") panel.items = localChat.libraryItems()
        refilter()
    }
    function refilter() {
        const q = panel.query.toLowerCase()
        panel.filtered = panel.items.filter(item =>
            (panel.filter === "All" || item.kind === panel.filter)
            && (!q || item.name.toLowerCase().includes(q)))
    }
    onFilterChanged: refilter()
    onQueryChanged: refilter()
    Component.onCompleted: refresh()

    function visibleItems() {
        const q = panel.query.toLowerCase()
        return panel.items.filter(item =>
            (panel.filter === "All" || item.kind === panel.filter)
            && (!q || item.name.toLowerCase().includes(q)))
    }
    function fmtSize(bytes) {
        if (bytes > 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + " MB"
        if (bytes > 1024) return Math.round(bytes / 1024) + " KB"
        return bytes + " B"
    }
    function fmtDate(mtime) {
        return new Date(mtime * 1000).toLocaleDateString(Qt.locale(), "d MMM")
    }
    function kindLabel(kind) {
        return {PDFs: "PDF", Images: "Image", Text: "Text", Created: "Created"}[kind] || kind
    }

    Row {
        width: parent.width; spacing: 8
        Rectangle {
            width: parent.width - addButton.width - 8; height: 40; radius: 9
            color: app.inset; border.color: searchInput.activeFocus ? app.green : app.line
            TextInput {
                id: searchInput
                objectName: "librarySearch"
                anchors { fill: parent; leftMargin: 12; rightMargin: 12 }
                verticalAlignment: TextInput.AlignVCenter
                font.family: app.sans; font.pixelSize: 14; color: app.ink
                onTextChanged: panel.query = text
            }
            Txt {
                visible: !searchInput.text
                anchors { left: parent.left; leftMargin: 12; verticalCenter: parent.verticalCenter }
                text: "Search files"; size: 14; color: app.muted
            }
        }
        Btn {
            id: addButton
            objectName: "libraryAdd"
            text: "Add files"; symbol: "plus"; size: 13; height: 40
            ink: app.accentText; fill: app.green; over: app.pressedGreen
            onClicked: addDialog.open()
        }
        FileDialog {
            id: addDialog
            fileMode: FileDialog.OpenFiles
            onAccepted: {
                if (typeof localChat === "undefined") return
                localChat.libraryImport(selectedFiles)
            }
        }
        Connections {
            target: typeof localChat === "undefined" ? null : localChat
            function onLibraryImported(result) {
                panel.refresh()
                if (result.errors && result.errors.length) app.toast(result.errors[0])
                else if (result.imported) app.toast(result.imported === 1 ? "File added to the library." : result.imported + " files added to the library.")
            }
        }
    }
    Row {
        spacing: 6
        Repeater {
            model: ["All", "PDFs", "Images", "Text", "Created"]
            Btn {
                required property string modelData
                objectName: "libraryFilter" + modelData
                text: modelData; size: 12; pad: 9; height: 30; curve: 15
                ink: panel.filter === modelData ? app.accentText : app.ink
                fill: panel.filter === modelData ? app.green : app.inset
                over: panel.filter === modelData ? app.pressedGreen : app.hover
                onClicked: panel.filter = modelData
            }
        }
    }
    DropArea {
        width: parent.width
        height: contentColumn.height
        keys: ["text/uri-list"]
        onDropped: drop => {
            if (typeof localChat === "undefined" || !drop.hasUrls) return
            localChat.libraryImport(drop.urls)
            drop.accepted = true
        }
        Column {
            id: contentColumn
            width: parent.width; spacing: 6
            Row {
                visible: panel.items.length === 0
                spacing: 8
                Txt { text: "Nothing here yet."; size: 13; color: app.muted }
                Btn {
                    objectName: "libraryEmptyAdd"
                    text: "Add files"; size: 12; ink: app.green
                    onClicked: addDialog.open()
                }
            }
            Repeater {
                model: panel.filtered
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    width: contentColumn.width; height: 52; radius: 10
                    color: rowHover.hovered ? app.hover : app.inset
                    border.color: app.line
                    readonly property bool isImage: modelData.kind === "Images"
                    // HoverHandler is not stolen by the action buttons' own MouseAreas,
                    // so the actions stay visible while the pointer moves onto them
                    HoverHandler { id: rowHover }
                    MouseArea {
                        id: rowMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        onClicked: if (typeof localChat !== "undefined") localChat.libraryOpen(row.modelData.path)
                    }
                    Row {
                        anchors { fill: parent; leftMargin: 10; rightMargin: 10 }
                        spacing: 10
                        Rectangle {
                            width: 46; height: 46; radius: 7
                            anchors.verticalCenter: parent.verticalCenter
                            color: app.dark ? "#242E29" : "#E9EDE8"
                            clip: true
                            Image {
                                visible: row.isImage
                                anchors.fill: parent
                                source: row.isImage ? "file://" + row.modelData.path : ""
                                fillMode: Image.PreserveAspectCrop
                                asynchronous: true
                            }
                            Glyph {
                                visible: !row.isImage
                                anchors.centerIn: parent
                                name: row.modelData.kind === "PDFs" || row.modelData.kind === "Created" ? "book-open" : "file-text"
                                size: 20; tint: app.muted
                            }
                        }
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - 46 - actions.width - 30
                            spacing: 2
                            Txt {
                                width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                                text: row.modelData.name; size: 14; weight: Font.DemiBold
                            }
                            Txt {
                                textFormat: Text.PlainText
                                text: panel.kindLabel(row.modelData.kind) + "  ·  " + panel.fmtSize(row.modelData.size) + "  ·  " + panel.fmtDate(row.modelData.mtime)
                                size: 12; color: app.muted
                            }
                        }
                        Row {
                            id: actions
                            // width stays reserved so the name column does not jump;
                            // only visibility toggles
                            visible: rowHover.hovered
                            width: 100
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 2
                            Btn {
                                objectName: "libraryAttach"
                                symbol: row.modelData.kind === "Images" ? "paperclip" : "book-open"; iconSize: 15; ink: app.muted; width: 32; height: 32
                                tip: row.modelData.kind === "Images" ? "Attach to chat" : "Add to course material"
                                onClicked: {
                                    app.dialog = ""
                                    const furl = "file://" + row.modelData.path
                                    const bookish = row.modelData.kind === "PDFs"
                                        || (typeof localChat !== "undefined" && localChat.textBookEligible(furl))
                                    if (bookish) app.addLibraryToShelf(row.modelData.path)
                                    else app.attachFile(furl)
                                }
                            }
                            Btn {
                                objectName: "libraryShow"
                                symbol: "folder-open"; iconSize: 15; ink: app.muted; width: 32; height: 32
                                tip: "Show in folder"
                                onClicked: if (typeof localChat !== "undefined") localChat.libraryShowInFolder(row.modelData.path)
                            }
                            Btn {
                                objectName: "libraryRemove"
                                symbol: "trash-2"; iconSize: 15; ink: app.muted; width: 32; height: 32
                                tip: "Remove"
                                onClicked: panel.confirmingRemove = row.modelData
                            }
                        }
                    }
                }
            }
            Rectangle {
                objectName: "libraryRemoveStrip"
                visible: panel.confirmingRemove !== null
                width: parent.width; height: visible ? removeColumn.height + 20 : 0; radius: 10
                color: app.dark ? "#2C211F" : "#FBF1EE"; border.color: app.sine
                Column {
                    id: removeColumn
                    x: 10; y: 10; width: parent.width - 20; spacing: 8
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: {
                            if (panel.confirmingRemove === null) return ""
                            let linked = typeof localChat !== "undefined" ? localChat.libraryLinkCount(panel.confirmingRemove.path) : 0
                            let base = "Move “" + panel.confirmingRemove.name + "” to the trash?"
                            if (linked > 0) base += " " + linked + (linked === 1 ? " memory note links" : " memory notes link") + " to this PDF — the links will stop working."
                            return base
                        }
                        size: 13
                    }
                    Row {
                        spacing: 8
                        Btn {
                            objectName: "libraryRemoveConfirm"
                            text: "Move to trash"; size: 13; ink: app.accentText; fill: app.sine; over: app.sine
                            onClicked: {
                                if (typeof localChat === "undefined") return
                                const result = localChat.libraryRemove(panel.confirmingRemove.path)
                                panel.confirmingRemove = null
                                panel.refresh()
                                if (result.error) app.toast(result.error)
                                else app.toast("Moved to trash.")
                            }
                        }
                        Btn {
                            text: "Cancel"; size: 13
                            onClicked: panel.confirmingRemove = null
                        }
                    }
                }
            }
        }
    }
}
