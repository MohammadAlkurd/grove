import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Textbook link dialog: opened when a PDF is dropped or picked. Asks how Grove
// should use the book — one-off page attachment or a private memory link with
// a chosen starting page. Nothing is written unless the learner explicitly
// reviews the exact plan and presses Apply.
FocusScope {
    id: book
    anchors.fill: parent
    visible: false
    property string bookUrl: ""
    property var info: ({})
    property bool linking: false
    property var destinations: []
    property string planError: ""
    property string planText: ""
    property string linkNotice: ""
    property bool planned: false

    function invalidatePlan() {
        planned = false
        planText = ""
    }
    onVisibleChanged: { if (!visible) { invalidatePlan(); planError = ""; localChat.cancelBookLink() } }
    function openFor(url) {
        bookUrl = url
        linking = false; planned = false; planText = ""; planError = ""; linkNotice = ""
        const result = localChat.bookInfo(url)
        if (result.error) { app.toast(result.error); return }
        info = result
        titleField.text = result.title || ""
        topicField.text = ""
        pageSpin.value = 1
        visualBox.checked = false
        refreshDestinations()
        visible = true
        forceActiveFocus()
    }
    function refreshDestinations() {
        const map = localChat.memoryMap()
        const nodes = {}
        for (const n of (map.nodes || [])) nodes[n.id] = n
        const kids = {}
        for (const e of (map.edges || [])) {
            if (e.parent === "pinned" || e.parent.indexOf("pin:") === 0) continue
            if (!kids[e.parent]) kids[e.parent] = []
            kids[e.parent].push(e.child)
        }
        const out = []
        const queue = [["root", 0]]
        const seen = {}
        while (queue.length) {
            const pair = queue.shift()
            const id = pair[0], depth = pair[1]
            if (seen[id]) continue  // reachable at any depth, each node once
            seen[id] = true
            if (id === "pinned" || id.indexOf("pin:") === 0) continue
            const node = nodes[id]
            if (!node) continue
            if (node.kind === "folder")
                out.push({id: id, title: (depth ? "  ".repeat(Math.min(depth, 8)) : "") + node.title})
            for (const child of (kids[id] || [])) queue.push([child, depth + 1])
        }
        destinations = out
        destCombo.currentIndex = 0
    }
    function pagePreview() {
        if (!info.count) return ""
        const result = localChat.bookPage(bookUrl, pageSpin.value, false)
        if (result.error) return result.error
        const first = (result.text || "").split("\n")[0].slice(0, 90)
        return "Printed label " + result.label + (first ? " · " + first : "")
    }

    Rectangle { anchors.fill: parent; color: app.dark ? "#99060908" : "#50203229" }
    MouseArea { anchors.fill: parent; onClicked: book.visible = false; onWheel: wheel => wheel.accepted = true }
    Rectangle {
        anchors.centerIn: parent
        width: Math.min(book.width - 60, 560)
        height: Math.min(book.height - 60, dialogColumn.implicitHeight + 52)
        color: app.surface; border.color: app.line; radius: 18
        MouseArea { anchors.fill: parent }
        Flickable {
            anchors { fill: parent; margins: 22 }
            contentHeight: dialogColumn.implicitHeight
            clip: true; boundsBehavior: Flickable.StopAtBounds
            Column {
                id: dialogColumn
                width: parent.width; spacing: 9
                RowLayout {
                    width: parent.width
                    Txt { text: "How should Grove use this textbook?"; size: 19; weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight }
                    Btn { objectName: "bookCancelX"; symbol: "x"; tip: "Cancel — nothing is written"; onClicked: book.visible = false }
                }
                Txt {
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 14
                    text: (book.info.title || "") + " — " + (book.info.count || 0) + " pages"
                }
                Txt {
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 12; color: app.muted
                    visible: (book.info.outline || []).length > 0
                    text: "Outline: " + (book.info.outline || []).slice(0, 8).map(o => o.title + " (p" + o.page + ")").join("  ·  ")
                }
                Row {
                    spacing: 8
                    Txt { text: "Start at PDF page"; size: 13; anchors.verticalCenter: parent.verticalCenter }
                    SpinBox {
                        id: pageSpin
                        objectName: "bookPageSpin"
                        from: 1; to: Math.max(1, book.info.count || 1); value: 1
                        editable: true
                        onValueChanged: book.invalidatePlan()
                    }
                    Txt {
                        objectName: "bookPagePreview"
                        size: 12; color: app.muted; width: 250; elide: Text.ElideRight
                        anchors.verticalCenter: parent.verticalCenter
                        text: book.visible ? book.pagePreview() : ""
                    }
                }
                CheckBox {
                    id: visualBox
                    objectName: "bookVisual"
                    text: "Also read pages visually (for vision models)"
                    checked: false
                    onCheckedChanged: book.invalidatePlan()
                }
                Row {
                    spacing: 8
                    Btn {
                        objectName: "bookAttachPage"
                        text: "Attach page"
                        tip: "One-off: insert this page's text" + (visualBox.checked ? " and image" : "") + " into the composer. Nothing is saved to memory."
                        onClicked: {
                            const result = localChat.bookPage(book.bookUrl, pageSpin.value, visualBox.checked)
                            if (result.error) { app.toast(result.error); return }
                            const item = { url: book.bookUrl, text: result.text || "",
                                           name: (book.info.title || "textbook") + " p" + result.page }
                            if (result.png) item.png = result.png
                            book.attachedPage(item)
                            book.visible = false
                        }
                    }
                    Btn {
                        objectName: "bookLinkStart"
                        text: "Link to memory…"
                        tip: "Create a memory note linking this textbook at the chosen starting page"
                        onClicked: { book.linking = true; book.planned = false; book.planText = ""; book.planError = "" }
                    }
                    Btn {
                        objectName: "bookCancel"
                        text: "Cancel"; ink: app.muted
                        onClicked: book.visible = false
                    }
                }
                Column {
                    visible: book.linking
                    width: parent.width; spacing: 7
                    Rectangle { width: parent.width; height: 1; color: app.edge }
                    Txt { text: "Link form"; size: 13; weight: Font.DemiBold }
                    TextField {
                        id: titleField
                        objectName: "bookTitle"
                        width: parent.width; placeholderText: "Note title, e.g. Physics textbook - Electromagnetism"
                        font.family: app.sans; font.pixelSize: 13
                        maximumLength: 80
                        onTextEdited: book.invalidatePlan()
                    }
                    TextField {
                        id: topicField
                        objectName: "bookTopic"
                        width: parent.width; placeholderText: "Topic or description (what this book covers)"
                        font.family: app.sans; font.pixelSize: 13
                        maximumLength: 600
                        onTextEdited: book.invalidatePlan()
                    }
                    Row {
                        spacing: 8
                        Txt { text: "Under"; size: 13; anchors.verticalCenter: parent.verticalCenter }
                        ComboBox {
                            id: destCombo
                            objectName: "bookDestination"
                            width: 240
                            model: book.destinations
                            textRole: "title"
                            onCurrentIndexChanged: book.invalidatePlan()
                        }
                    }
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 12; color: app.muted
                        text: "When course memory is enabled, opened textbook pages can be sent to the selected provider as untrusted reference."
                    }
                    Txt {
                        objectName: "bookPlanText"
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 13
                        visible: !!book.planText; text: book.planText
                    }
                    Txt {
                        objectName: "bookPlanError"
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 12; color: app.sine
                        visible: !!book.planError; text: book.planError
                    }
                    Txt {
                        objectName: "bookLinked"
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText; size: 12; color: app.green
                        visible: !!book.linkNotice; text: book.linkNotice
                    }
                    Row {
                        spacing: 8
                        Btn {
                            objectName: "bookPrepare"
                            text: "Review plan"
                            onClicked: {
                                const dest = book.destinations[destCombo.currentIndex]
                                if (!dest) { book.planError = "Choose a destination."; return }
                                const result = localChat.planBookLink(book.bookUrl, dest.id, titleField.text,
                                                                      topicField.text, pageSpin.value, visualBox.checked)
                                if (result.error) { book.planError = result.error; book.planned = false; book.planText = ""; return }
                                book.planError = ""
                                const after = (result.review && result.review[0]) ? (result.review[0].after || "") : ""
                                book.planText = result.plan + (visualBox.checked ? " · visual reading on" : " · text only")
                                    + "\n\nNote contents:\n" + after + "\n\nApply?"
                                book.planned = true
                            }
                        }
                        Btn {
                            objectName: "bookApplyLink"
                            text: "Apply"
                            visible: book.planned
                            tip: "Write the memory note and private textbook link now"
                            onClicked: {
                                const result = localChat.applyBookLink()
                                if (result.error) { book.planError = result.error; return }
                                // dialog stays open: the same book can be linked to
                                // further nodes at other starting pages right away
                                book.linkNotice = "Linked. You can link the same book to another node or start page, or close."
                                book.planned = false; book.planText = ""; book.planError = ""
                            }
                        }
                    }
                }
            }
        }
    }
    signal attachedPage(var item)
}
