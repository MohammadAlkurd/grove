import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

FocusScope {
    id: overlay
    anchors.fill: parent
    visible: app.dialog !== ""
    onVisibleChanged: if (visible) forceActiveFocus()
    readonly property var pages: ({
        search: ["Search chats", search], settings: ["Models & privacy", settings],
        library: ["Library", library], document: [app.docs[app.documentIndex].title, documentPage],
        goals: ["Study goals", goals],
        diagram: ["The unit circle", diagram],
        manage: ["Manage chat", manage],
        tools: ["Tools", tools]
    })
    Rectangle { anchors.fill: parent; color: app.dark ? "#99060908" : "#50203229" }
    MouseArea { anchors.fill: parent; onClicked: app.dialog = ""; onWheel: wheel => wheel.accepted = true }
    Rectangle {
        anchors.centerIn: parent
        color: app.surface
        border.color: app.line
        radius: 20
        width: Math.min(app.width - 70, app.dialog === "diagram" ? 960 : 530)
        height: Math.min(app.height - 65, page.implicitHeight + 104)
        MouseArea { anchors.fill: parent }
        RowLayout {
            x: 26; y: 18; width: parent.width - 44
            Btn {
                visible: app.dialog === "document"
                symbol: "arrow-left"; tip: "Library"; onClicked: app.dialog = "library"
            }
            Txt {
                Layout.fillWidth: true
                text: overlay.visible ? overlay.pages[app.dialog][0] : ""
                elide: Text.ElideRight; size: 21; weight: Font.DemiBold
            }
            Btn { symbol: "x"; tip: "Close   Esc"; onClicked: app.dialog = "" }
        }
        Flickable {
            id: settingsFlickable
            objectName: "settingsFlickable"
            x: 26; y: 76; width: parent.width - 52; height: parent.height - 100
            contentHeight: page.implicitHeight; clip: true
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { width: 5 }
            Loader {
                id: page
                width: parent.width
                sourceComponent: overlay.visible ? overlay.pages[app.dialog][1] : null
                onLoaded: parent.contentY = 0
            }
        }
    }
    component Body: Txt {
        width: parent.width; color: app.muted; wrapMode: Text.Wrap
        lineHeight: 1.25; size: 15
    }
    component SearchBox: TextField {
        width: parent.width; height: 43; leftPadding: 12
        font.family: app.sans; font.pixelSize: 15; color: app.ink
        placeholderTextColor: app.muted
        background: Rectangle { color: app.inset; border.color: parent.activeFocus ? app.green : app.line; radius: 9 }
    }
    Component {
        id: search
        Column {
            spacing: 6
            SearchBox { id: query; placeholderText: "Search by topic or subject"; Component.onCompleted: forceActiveFocus() }
            Repeater {
                model: app.chats
                Btn {
                    required property int index
                    required property var modelData
                    visible: !modelData.deleted && (modelData.title+" "+modelData.subject).toLowerCase().includes(query.text.toLowerCase())
                    width: parent.width; symbol: "message-square"; text: modelData.title
                    hint: (modelData.archived ? "archived · " : "") + modelData.subject; start: true
                    height: 44; onClicked: app.selectChat(index)
                }
            }
            Body { visible: !app.chats.some(c => !c.deleted && (c.title+" "+c.subject).toLowerCase().includes(query.text.toLowerCase())); text: "No chats found." }
        }
    }
    Component {
        id: library
        Column {
            spacing: 12
            Body { text: "Study materials for the unit circle" }
            Repeater {
                model: app.docs
                Btn {
                    required property int index
                    required property var modelData
                    width: parent.width; height: 58; fill: app.inset; start: true
                    text: modelData.title; hint: modelData.meta; symbol: "book-open"; trailing: "chevron-right"
                    onClicked: app.showDoc(index)
                }
            }
            Body { text: "These sample pages show how citations open alongside your chat."; size: 13 }
        }
    }
    Component {
        id: documentPage
        Column {
            spacing: 18
            Txt { text: app.docs[app.documentIndex].meta; color: app.green; weight: Font.DemiBold }
            Rectangle {
                width: parent.width; height: excerpt.height + 50; radius: 6; color: app.dark ? "#24241F" : "#FAF8F0"
                Column {
                    id: excerpt; x: 22; y: 24; width: parent.width-44; spacing: 20
                    Txt { text: "The unit circle"; font.family: app.serif; size: 24; weight: Font.DemiBold }
                    Body { font.family: app.serif; size: 17; color: app.ink; text: app.docs[app.documentIndex].body }
                    Txt { anchors.horizontalCenter: parent.horizontalCenter; font.family: app.serif; size: 23; text: "x² + y² = 1" }
                    Body { font.family: app.serif; size: 17; color: app.ink; text: app.docs[app.documentIndex].note }
                }
            }
            Body { text: "Illustrative excerpt · UI preview"; size: 12 }
        }
    }
    Component {
        id: goals
        Column {
            spacing: 6
            Body { text: "Trig fundamentals   ·   " + app.completed + " of 5 complete" }
            Repeater {
                model: app.goals
                Btn {
                    required property int index
                    required property string modelData
                    width: parent.width; start: true; text: modelData; height: 44
                    symbol: app.done[index] ? "circle-check" : "circle-dot"
                    ink: app.done[index] ? app.green : app.ink
                    onClicked: {
                        let done = app.done.slice()
                        done[index] = !done[index]; app.done = done
                    }
                }
            }
        }
    }
    Component {
        id: manage
        Column {
            id: managePage
            spacing: 8
            readonly property int target: app.managedIndex
            readonly property bool valid: target >= 0 && target < app.chats.length && !app.chats[target].deleted
            readonly property var entry: valid ? app.chats[target] : ({})
            readonly property bool archived: !!entry.archived
            readonly property bool generating: app.pendingChat === target
            readonly property bool summarizing: typeof conversation !== "undefined" && conversation.summarySource === target
            // count successful exchanges for the summary cue
            readonly property int successfulPairs: {
                const msgs = entry.messages || []
                let count = 0
                for (let j = 1; j < msgs.length; j += 2)
                    if (msgs[j].usage && !msgs[j].error) count++
                return count
            }
            Body {
                visible: !parent.valid
                text: "This chat is no longer available."
            }
            SearchBox {
                id: renameBox
                objectName: "manageTitle"
                visible: parent.valid
                maximumLength: 80
                text: parent.valid ? parent.entry.title || "" : ""
                placeholderText: "Chat title"
                Keys.onReturnPressed: renameAction.clicked()
            }
            Row {
                visible: parent.valid
                spacing: 8
                Btn {
                    id: renameAction
                    objectName: "manageRename"
                    text: "Rename"; symbol: "pencil"; size: 13
                    enabled: renameBox.text.trim().length > 0 && renameBox.text.trim() !== managePage.entry.title
                    onClicked: {
                        if (app.renameChat(managePage.target, renameBox.text))
                            app.toast("Chat renamed.")
                    }
                }
                Btn {
                    objectName: "managePin"
                    text: managePage.entry.pinned ? "Unpin" : "Pin"
                    symbol: managePage.entry.pinned ? "pin-off" : "pin"; size: 13
                    onClicked: app.pinChat(managePage.target)
                }
                Btn {
                    objectName: "manageArchive"
                    text: managePage.archived ? "Restore" : "Archive"
                    symbol: "archive"; size: 13
                    enabled: managePage.archived || !managePage.generating
                    tip: managePage.generating ? "Wait for the current answer first" : ""
                    onClicked: {
                        if (managePage.archived) app.restoreChat(managePage.target)
                        else {
                            app.archiveChat(managePage.target)
                            if (app.dialog === "manage") app.dialog = ""
                        }
                    }
                }
            }
            Body {
                visible: managePage.valid && managePage.archived
                size: 12
                text: "Archived chats are session-only: they stay out of the way until you restore them, and clearing them happens when you quit."
            }
            Rectangle { width: parent.width; height: 1; color: app.line; visible: parent.valid }
            Column {
                visible: parent.valid
                width: parent.width; spacing: 5
                Btn {
                    objectName: "manageSummarize"
                    width: parent.width; height: 44; start: true; pad: 13
                    symbol: "scan-text"; size: 13
                    text: managePage.summarizing ? "Summarizing…" : "Summarize & continue"
                    enabled: managePage.successfulPairs > 0 && !managePage.generating && !managePage.summarizing && app.pendingChat === -1
                    onClicked: conversation.summarize(managePage.target)
                }
                Body {
                    size: 12
                    text: (managePage.summarizing
                        ? "The selected model is reading bounded excerpts. Stop keeps the original chat untouched."
                        : (app.modelSettings.provider.cloud ? "Cloud" : "Local") + " · " + app.modelSettings.model
                          + " receives bounded text excerpts — the opening and most recent exchanges only, no files or images — and the result opens as an editable draft in a NEW chat. Nothing is sent automatically.")
                    wrapMode: Text.Wrap
                }
                Btn {
                    objectName: "manageSummaryStop"
                    visible: managePage.summarizing
                    text: "Stop"; symbol: "x"; size: 12; ink: app.sine
                    onClicked: conversation.cancelSummary()
                }
                Body {
                    visible: managePage.successfulPairs > 6
                    size: 12
                    text: "Long chat: new turns only include the latest six exchanges. Summary uses the opening and up to 11 recent exchanges; details may be omitted."
                }
            }
            Rectangle { width: parent.width; height: 1; color: app.line; visible: parent.valid }
            Row {
                visible: parent.valid
                spacing: 8
                property bool confirming: false
                Btn {
                    objectName: "manageDelete"
                    text: parent.confirming ? "" : "Delete"
                    visible: !parent.confirming
                    symbol: "trash-2"; size: 13; ink: app.sine
                    enabled: !managePage.generating
                    tip: managePage.generating ? "Wait for the current answer first" : ""
                    onClicked: parent.confirming = true
                }
                Txt {
                    visible: parent.confirming
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Delete permanently?"; size: 13; color: app.sine
                }
                Btn {
                    objectName: "manageDeleteConfirm"
                    visible: parent.confirming
                    text: "Yes, delete"; size: 13; ink: app.accentText; fill: app.sine; over: app.sine
                    onClicked: {
                        const i = managePage.target
                        app.deleteChat(i)
                        app.dialog = ""
                    }
                }
                Btn {
                    objectName: "manageCancel"
                    text: "Cancel"; size: 13
                    onClicked: {
                        if (parent.confirming) parent.confirming = false
                        else app.dialog = ""
                    }
                }
            }
        }
    }
    Component {
        id: settings
        Column {
            spacing: 14
            Btn {
                objectName: "manageToolsSettings"
                width: parent.width; start: true; symbol: "globe"; trailing: "chevron-right"
                text: "Tools"
                hint: "MCP servers the tutor may use"
                onClicked: app.dialog = "tools"
            }
            ProviderPicker {
                width: parent.width
                editingMemory: app.memoryActive && !app.modelSettings.prefs.shared
                onRevealChecks: settingsFlickable.contentY = 0
            }
        }
    }
    Component {
        id: tools
        ToolsPanel { width: parent.width }
    }
    Component { id: diagram; UnitCircle { expanded: true; implicitHeight: Math.min(560, app.height - 190) } }
}
