import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

ListView {
    id: files
    objectName: "attachments"
    property var items: []
    function pick() { picker.open() }
    function pasteImages() {
        if (typeof localChat === "undefined") return false
        const content = localChat.clipboardImages()
        if (content.urls) attach(content.urls)
        else if (content.image) {
            items = items.concat(content.image)
            Qt.callLater(() => positionViewAtEnd())
        } else if (content.error) app.toast(content.error)
        else return false
        return true
    }
    property var pdfHandler: null
    function attach(urls) {
        const updated = items.slice()
        for (const file of urls) {
            const url = file.toString()
            // PDFs are textbooks, not plain attachments: the book dialog asks
            // how Grove should use them before anything is sent or written
            const bigText = /\.(txt|md)$/i.test(url) && typeof localChat !== "undefined" && localChat.textBookEligible(url)
            if ((/\.pdf$/i.test(url) || bigText) && pdfHandler) { pdfHandler(url); continue }
            if (!updated.some(f => f.url === url))
                updated.push({ url, name: decodeURIComponent(url.split("/").pop()) })
        }
        items = updated
        Qt.callLater(() => positionViewAtEnd())
    }
    FileDialog {
        id: picker
        title: "Attach files to Grove"
        fileMode: FileDialog.OpenFiles
        nameFilters: ["All files (*)", "Images (*.png *.jpg *.jpeg *.webp *.gif *.bmp)", "Documents (*.pdf *.txt *.md *.docx *.pptx)"]
        onAccepted: files.attach(selectedFiles)
    }
    visible: count > 0
    height: 48; spacing: 8; clip: true
    orientation: ListView.Horizontal
    boundsBehavior: Flickable.StopAtBounds
    ScrollBar.horizontal: ScrollBar { height: 5 }
    model: items
    delegate: Rectangle {
        id: chip
        required property var modelData
        required property int index
        readonly property bool picture: /\.(png|jpe?g|webp|gif|bmp)$/i.test(modelData.name)
        width: Math.min(230, filename.implicitWidth + 82); height: 40; radius: 10; color: app.hover
        RowLayout {
            anchors { fill: parent; leftMargin: 8; rightMargin: 4 }
            Image {
                id: thumbnail
                source: chip.picture ? chip.modelData.url : ""
                sourceSize: Qt.size(72,72); asynchronous: true; autoTransform: true
                visible: status === Image.Ready
                Layout.preferredWidth: 28; Layout.preferredHeight: 28; fillMode: Image.PreserveAspectCrop; clip: true
            }
            Glyph { name: "file-text"; visible: !thumbnail.visible; tint: app.green }
            Txt { id: filename; text: chip.modelData.name; textFormat: Text.PlainText; elide: Text.ElideMiddle; size: 13; Layout.fillWidth: true }
            Btn {
                tip: "Remove " + chip.modelData.name; symbol: "x"; iconSize: 15; implicitHeight: 27
                onClicked: files.items = files.items.filter((file,i) => i !== chip.index)
            }
        }
    }
}
