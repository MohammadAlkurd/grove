import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

FocusScope {
    id: overlay
    anchors.fill: parent
    visible: app.dialog !== ""
    onVisibleChanged: if (visible) forceActiveFocus()
    readonly property var pages: ({
        search: ["Search chats", search], settings: ["Settings", settings],
        library: ["Library", library],
        manage: ["Chat", manage],
        tools: ["Tools", tools]
    })
    Rectangle { anchors.fill: parent; color: app.dark ? "#99060908" : "#50203229" }
    MouseArea { anchors.fill: parent; onClicked: app.dialog = ""; onWheel: wheel => wheel.accepted = true }
    Rectangle {
        anchors.centerIn: parent
        color: app.surface
        border.color: app.line
        radius: 20
        width: Math.min(app.width - 70, app.dialog === "library" ? 860 : 530)
        height: Math.min(app.height - 65, page.implicitHeight + 104)
        MouseArea { anchors.fill: parent }
        RowLayout {
            x: 26; y: 18; width: parent.width - 44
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
    FileDialog {
        id: exportDialog
        fileMode: FileDialog.SaveFile
        nameFilters: ["Markdown (*.md)", "JSON (*.json)"]
        onAccepted: {
            if (typeof localChat === "undefined") return
            let path = decodeURIComponent(selectedFile.toString().replace(/^file:\/\//, ""))
            if (!/\.(md|json)$/i.test(path))
                path += selectedNameFilter.indexOf("json") >= 0 ? ".json" : ".md"
            const error = localChat.exportChat(app.chats[app.managedIndex].id, path)
            if (error) app.toast(error)
            else app.toast("Chat exported.")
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
            property var results: []
            function runSearch() {
                const text = query.text.trim()
                results = text && typeof localChat !== "undefined" ? localChat.searchChats(text) : []
            }
            SearchBox {
                id: query; objectName: "searchChatsBox"; placeholderText: "Search chats"
                Component.onCompleted: forceActiveFocus()
                onTextChanged: searchDebounce.restart()
            }
            Timer {
                id: searchDebounce; interval: 150; repeat: false
                onTriggered: parent.runSearch()
            }
            Repeater {
                model: parent.results
                delegate: Column {
                    required property var modelData
                    width: parent.width; spacing: 1
                    Btn {
                        width: parent.width; symbol: "message-square"; text: modelData.title || "Chat"
                        start: true; height: 40
                        onClicked: {
                            for (let i = 0; i < app.chats.length; i++)
                                if (app.chats[i].id === modelData.id) { app.selectChat(i); return }
                        }
                    }
                    Txt {
                        objectName: "searchSnippet"
                        visible: !!modelData.snippet
                        text: modelData.snippet || ""
                        size: 12; color: app.muted
                        maximumLineCount: 1; elide: Text.ElideRight
                        width: parent.width - 16; x: 12
                    }
                }
            }
            Body { visible: query.text.trim().length > 0 && !parent.results.length; text: "No chats found." }
        }
    }
    Component {
        id: library
        LibraryPanel { width: parent.width }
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
                function commit() {
                    if (text.trim().length > 0 && text.trim() !== managePage.entry.title)
                        if (app.renameChat(managePage.target, text))
                            app.toast("Chat renamed.")
                }
                Keys.onReturnPressed: commit()
                onActiveFocusChanged: if (!activeFocus) commit()
            }
            Row {
                visible: parent.valid
                spacing: 8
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
                Btn {
                    objectName: "manageExport"
                    text: "Export"
                    symbol: "share"; size: 13
                    visible: typeof localChat !== "undefined" && !!managePage.entry.id
                    onClicked: exportDialog.open()
                }
            }
            Body {
                visible: managePage.valid && managePage.archived
                size: 12
                text: "Archived chats are saved but hidden from Recent until you restore them."
            }
            Rectangle { width: parent.width; height: 1; color: app.line; visible: parent.valid }
            Column {
                visible: parent.valid
                width: parent.width; spacing: 5
                Btn {
                    objectName: "manageSummarize"
                    width: parent.width; height: 44; start: true; pad: 13
                    symbol: "scan-text"; size: 13
                    text: managePage.summarizing ? "Summarizing…" : "Summarize and continue"
                    enabled: managePage.successfulPairs > 0 && !managePage.generating && !managePage.summarizing && app.pendingChat === -1
                    onClicked: conversation.summarize(managePage.target)
                }
                Body {
                    size: 12
                    text: managePage.summarizing
                        ? "The model is reading a short excerpt. Stop keeps the original chat untouched."
                        : "Starts a new chat with a short summary of this one. You can edit it first."
                          + (app.modelSettings.provider.cloud ? " The text is sent to " + app.modelSettings.provider.name + "." : "")
                    wrapMode: Text.Wrap
                }
                Btn {
                    objectName: "manageSummaryStop"
                    visible: managePage.summarizing
                    text: "Stop"; symbol: "x"; size: 12; ink: app.sine
                    onClicked: conversation.cancelSummary()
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
                    visible: parent.confirming
                    text: "Cancel"; size: 13
                    onClicked: parent.confirming = false
                }
            }
        }
    }
    Component {
        id: settings
        Column {
            spacing: 14
            property var revealTarget: null
            objectName: "settingsPage"
            readonly property var store: app.modelSettings
            function revealChecks(section) {
                revealTarget = section
                revealTimer.restart()
            }
            Timer {
                id: revealTimer
                interval: 60; repeat: true
                property int ticks: 0
                onTriggered: {
                    const section = parent.revealTarget
                    if (!section) { stop(); return }
                    const p = section.mapToItem(settingsFlickable.contentItem, 0, 0)
                    const bottom = p.y + section.height
                    const maxY = Math.max(0, settingsFlickable.contentHeight - settingsFlickable.height)
                    settingsFlickable.contentY = Math.max(0, Math.min(bottom - settingsFlickable.height, maxY))
                    ticks += 1
                    if (ticks >= 8) { stop(); ticks = 0 }
                }
                onRunningChanged: if (running) ticks = 0
            }
            ProviderPicker {
                width: parent.width
                editingMemory: app.memoryActive && !app.modelSettings.prefs.shared
            }
            Btn {
                objectName: "manageToolsSettings"
                width: parent.width; start: true; symbol: "globe"; trailing: "chevron-right"
                text: "Tools"
                hint: "Search, PDFs, MCP servers"
                onClicked: app.dialog = "tools"
            }
            Btn {
                objectName: "keepThinkingToggle"
                width: parent.width; start: true; symbol: "brain"
                text: "Keep thinking between steps"
                hint: "Helps multi-step replies; turn off to compare"
                trailing: (typeof localChat !== "undefined" && localChat.keepThinkingOn()) ? "check" : ""
                onClicked: {
                    if (typeof localChat === "undefined") return
                    localChat.setKeepThinking(!localChat.keepThinkingOn())
                    refresh()
                }
                function refresh() { trailing = localChat.keepThinkingOn() ? "check" : "" }
            }
            Column {
                width: parent.width; spacing: 8
                property bool open: false
                Btn {
                    objectName: "testModelToggle"
                    width: parent.width; start: true
                    symbol: "check-check"
                    text: "Test this model"
                    trailing: parent.open ? "chevron-down" : "chevron-right"
                    ink: app.muted
                    onClicked: {
                        parent.open = !parent.open
                        if (parent.open) revealChecks(checksSection)
                    }
                }
                Column {
                    id: checksSection
                    visible: parent.open
                    width: parent.width; spacing: 6
                Column {
                    width: parent.width; spacing: 6
                    Txt { text: "Prompt checks"; weight: Font.DemiBold; size: 15 }
                    Txt {
                        objectName: "promptCheckStatus"
                        width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                        text: store.checkStatus; visible: text.length > 0
                        color: store.checksRunning ? app.green : app.muted; size: 13
                    }
                    Txt {
                        width: parent.width; elide: Text.ElideRight
                        text: store.model + "  ·  " + store.provider.name + "  ·  Effort: " + store.label(store.effort)
                        color: app.muted; size: 13
                    }
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 13
                        lineHeight: 1.2; textFormat: Text.PlainText
                        text: "Sends six sample questions, none of your data."
                    }
                    Row {
                        spacing: 8
                        Btn {
                            objectName: "resumePromptChecks"
                            text: "Resume from case " + store.resumeCase
                            visible: store.resumeCase > 0 && store.runKey === store.checkKey
                            enabled: app.pendingChat === -1 && !store.checksRunning && store.ready
                            implicitHeight: 32; size: 13; ink: app.green
                            onClicked: {
                                store.checkStatus = "Running..."
                                store.checksRunning = true
                                revealChecks(checksSection)
                                localChat.resumeChecks(store.provider, store.model, store.effort)
                            }
                        }
                        Btn {
                            objectName: "runPromptChecks"
                            text: store.checksRunning ? (store.checkStatus || "Running...") : (store.resumeCase > 0 && store.runKey === store.checkKey) ? "Start over" : "Run 6 prompt checks"
                            symbol: "check-check"; fill: app.green; ink: app.accentText; over: app.pressedGreen
                            implicitHeight: 32; size: 13
                            enabled: app.pendingChat === -1 && !store.checksRunning && store.ready
                            onClicked: {
                                store.checkReport = ""
                                store.checkStatus = "Running..."
                                store.checksRunning = true
                                revealChecks(checksSection)
                                store.runKey = store.checkKey
                                localChat.startChecks(store.provider, store.model, store.effort)
                            }
                        }
                        Btn {
                            objectName: "copyPromptChecks"
                            text: "Copy results"; visible: store.checkReport.length > 0; ink: app.green
                            implicitHeight: 32; size: 13
                            onClicked: {
                                checkOutput.selectAll()
                                checkOutput.copy()
                                checkOutput.deselect()
                                app.toast("Prompt check results copied")
                            }
                        }
                        Btn {
                            objectName: "stopPromptChecks"
                            text: "Stop"; visible: store.checksRunning; ink: app.sine
                            implicitHeight: 32; size: 13
                            onClicked: localChat.stopChecks()
                        }
                    }
                    ScrollView {
                        id: checksScroll
                        objectName: "promptCheckScroll"
                        width: parent.width; height: 168; clip: true
                        visible: store.checksRunning || store.checkReport.length > 0
                        TextArea {
                            id: checkOutput
                            objectName: "promptCheckOutput"
                            width: checksScroll.availableWidth
                            text: store.checkReport
                            readOnly: true; selectByMouse: true
                            wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                            color: app.ink; font.family: app.sans; font.pixelSize: 13
                            background: Rectangle { color: app.inset; border.color: app.line; radius: 9 }
                        }
                    }
                }
                }
            }
            Rectangle { width: parent.width; height: 1; color: app.line }
            Column {
                width: parent.width; spacing: 6
                property bool confirming: false
                Btn {
                    objectName: "deleteAllChats"
                    width: parent.width; start: true; symbol: "trash-2"; ink: app.sine
                    visible: !parent.confirming
                    text: "Delete all chats"
                    onClicked: parent.confirming = true
                }
                Row {
                    visible: parent.confirming
                    spacing: 8
                    Txt {
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Delete every saved chat?"; size: 13; color: app.sine
                    }
                    Btn {
                        objectName: "deleteAllChatsConfirm"
                        text: "Yes, delete all"; size: 13; ink: app.accentText; fill: app.sine; over: app.sine
                        onClicked: {
                            if (typeof localChat !== "undefined") localChat.deleteAllChats()
                            const next = app.chats.slice()
                            for (let i = 0; i < next.length; i++) {
                                if (!next[i].deleted && i !== app.current) {
                                    if (typeof localChat !== "undefined") localChat.dropCourseChat(i)
                                    next[i] = {deleted: true, title: ""}
                                }
                            }
                            app.chats = next
                            parent.confirming = false
                            app.toast("All saved chats deleted.")
                        }
                    }
                    Btn {
                        text: "Cancel"; size: 13
                        onClicked: parent.confirming = false
                    }
                }
            }

        }
    }
    Component {
        id: tools
        ToolsPanel { width: parent.width }
    }
}
