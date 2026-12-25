import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtCore

ApplicationWindow {
    id: app
    visible: true
    title: "Grove"
    width: Math.min(1540, Screen.desktopAvailableWidth - 50)
    height: Math.min(988, Screen.desktopAvailableHeight - 80)
    minimumWidth: 730
    minimumHeight: 584
    property url preferencesUrl: Qt.resolvedUrl("../../.grove-ui.ini")
    Settings {
        id: preferences
        location: app.preferencesUrl
        property bool dark: false
        property int intensity: 1
        property int sidebarWidth: 0
        property int shelfWidth: 0
    }
    property alias dark: preferences.dark
    property alias intensity: preferences.intensity
    property var sessionOverride: null
    ModelSettings { id: models; overrideSelection: app.sessionOverride }
    property alias modelSettings: models
    readonly property bool modelsReadyProbe: models.ready
    readonly property string modelsErrorProbe: models.error
    readonly property string modelsModelProbe: models.model
    color: dark ? "#171D1B" : "#FFFFFF"
    palette.window: color
    palette.base: surface
    palette.text: ink
    palette.windowText: ink
    palette.highlight: dark ? "#356555" : "#B2DECD"
    palette.highlightedText: ink
    FontLoader { id: dm; source: "assets/fonts/dmsans.ttf" }
    FontLoader { id: sourceSerif; source: "assets/fonts/sourceserif4.ttf" }
    readonly property string sans: dm.name
    readonly property string serif: sourceSerif.name
    readonly property color ink: dark ? "#EBF2ED" : "#212D28"
    readonly property color muted: dark ? "#A8B9B1" : "#65726B"
    readonly property color green: dark ? "#8BE0BA" : "#12634E"
    readonly property color accentText: dark ? "#102E23" : "#FFFFFF"
    readonly property color pressedGreen: dark ? "#A5EBCD" : "#0D523F"
    readonly property color mint: dark ? "#244437" : "#E1EFE8"
    readonly property color line: dark ? "#333E39" : "#E4E7E2"
    readonly property color hover: dark ? "#313E38" : "#EEF1ED"
    readonly property color surface: dark ? "#202925" : "#FFFFFF"
    readonly property color inset: dark ? "#141B18" : "#F7F9F6"
    readonly property color edge: dark ? "#3B4C44" : "#D4DBD5"
    readonly property color cosine: dark ? "#8AB9FF" : "#3168B8"
    readonly property color sine: dark ? "#FFA17B" : "#C05630"
    readonly property int sideWidth: width >= 1450 ? 265 : 237
    // user-resizable panel widths: 0 means the default; both clamp so the
    // chat column never drops below ~420px no matter the window size
    function clampSidebar(w) {
        const dockedShelf = (shelfOpen && width >= 900 && !memoryActive)
            ? (preferences.shelfWidth > 0 ? preferences.shelfWidth : 330) : 0
        const maxByWindow = Math.max(200, width - dockedShelf - 420 - 12)
        return Math.max(200, Math.min(380, Math.min(w, maxByWindow)))
    }
    function clampShelf(w) {
        const side = showNav ? (preferences.sidebarWidth > 0 ? preferences.sidebarWidth : sideWidth) : 0
        const maxByWindow = Math.max(280, width - side - 420 - 12)
        return Math.max(280, Math.min(900, Math.min(w, maxByWindow)))
    }
    readonly property int effectiveSideWidth: clampSidebar(preferences.sidebarWidth > 0 ? preferences.sidebarWidth : sideWidth)
    readonly property int effectiveShelfWidth: clampShelf(preferences.shelfWidth > 0 ? preferences.shelfWidth : 330)
    property bool showNav: width >= 960
    property string dialog: ""
    readonly property var modes: [
        { key: "normal", label: "Normal", icon: "message-circle", tip: "Chat freely with your memory and tools", placeholder: "Message Grove…", welcome: "How can I help?" },
        { key: "teach", label: "Teach", icon: "book-open", tip: "Explain with examples", placeholder: "Ask your tutor…", welcome: "What would you like to learn?" },
        { key: "guide", label: "Guide", icon: "compass", tip: "Guide me with questions", placeholder: "Talk through your reasoning…", welcome: "What are you working on?", intensity: true }
    ]
    readonly property var mode: modes.find(m => m.key === chat.mode) || modes[1]
    readonly property bool live: typeof localChat !== "undefined"
    property int pendingChat: -1
    property string partial: ""
    property var lastUsage: ({})
    property string lastError: ""
    Component.onCompleted: {
        if (typeof localChat !== "undefined") {
            const saved = localChat.sessionsList()
            const info = localChat.sessionsInfo()
            if (info.memoryOnly && info.error) Qt.callLater(toast, info.error)
            for (const row of saved) {
                chats = chats.concat({
                    id: row.id, title: row.title || "Chat", mode: row.mode || "normal",
                    pinned: !!row.pinned, archived: !!row.archived, draft: row.draft || "",
                    created: row.created || 0, updated: row.updated || 0, extra: row.extra || {},
                    messageCount: row.messageCount || 0
                })
            }
        }
        newChat()
    }
    // persist metadata once a chat is real (has messages) or explicitly acted on
    function persistMeta(i) {
        if (typeof localChat === "undefined" || i < 0 || i >= chats.length) return
        const c = chats[i]
        if (!c.id || c.deleted) return
        localChat.saveChatMeta({id: c.id, title: c.title || "", mode: c.mode || "normal",
                                pinned: !!c.pinned, archived: !!c.archived, draft: c.draft || "",
                                created: c.created || 0, updated: c.updated || 0, extra: c.extra || {}})
    }
    function touchChat(i) {
        if (i < 0 || i >= chats.length) return
        updateChat({updated: Date.now() / 1000}, i)
        persistMeta(i)
    }
    function ensureLoaded(i) {
        if (typeof localChat === "undefined" || i < 0 || i >= chats.length) return
        const c = chats[i]
        if (c.messages === undefined && c.id)
            updateChat({messages: localChat.loadChatMessages(c.id)}, i)
        else if (c.messages === undefined)
            updateChat({messages: []}, i)
    }
    readonly property bool localOnly: !models.provider.cloud
    property int current: 0
    property var chats: []
    readonly property var chat: chats[current] || ({title: "", mode: "normal", messages: []})
    function updateChat(values, index = current) {
        const next = chats.slice()
        next[index] = Object.assign({}, next[index], values)
        chats = next
    }
    property bool memoryActive: false
    property bool shelfOpen: false
    property var shelfPanel: null
    function openMemory(tab = "chat") {
        dialog = ""
        if (!memoryActive) conversation.saveState()
        memoryLoader.active = true
        memoryActive = true
        memoryLoader.item.openTab(tab)
        if (width < 960) showNav = false
    }
    function leaveMemory() {
        if (!memoryActive) return
        memoryActive = false
        conversation.restoreState()
    }
    function selectChat(i) {
        dialog = ""
        leaveMemory()
        ensureLoaded(i)
        if (i === current) return
        conversation.saveState()
        current = i
        conversation.restoreState()
        // the shelf belongs to whichever chat is shown: a reader left open on
        // another chat's book must not follow the switch
        if (shelfPanel) shelfPanel.backToList()
    }
    function newChat() {
        const id = typeof localChat !== "undefined" ? localChat.newChatId() : ""
        chats = chats.concat({id: id, title: "New chat", messages: [], mode: "normal",
                              created: Date.now() / 1000, updated: Date.now() / 1000})
        selectChat(chats.length - 1)
    }
    property int managedIndex: -1
    function manageChat(i) {
        ensureLoaded(i)
        managedIndex = i
        dialog = "manage"
    }
    function renameChat(i, title) {
        title = (title || "").trim().slice(0, 80)
        if (!title || i < 0 || i >= chats.length || chats[i].deleted) return false
        updateChat({title: title}, i)
        touchChat(i)
        return true
    }
    function pinChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        updateChat({pinned: !chats[i].pinned}, i)
        persistMeta(i)
    }
    function archiveChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted || chats[i].archived) return
        if (pendingChat === i) return  // never archive a generating chat
        if (current === i) leaveChatBefore(i)
        updateChat({archived: true}, i)
        persistMeta(i)
    }
    function restoreChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        updateChat({archived: false}, i)
        persistMeta(i)
    }
    function deleteChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        if (pendingChat === i) return  // never delete a generating chat
        if (current === i) leaveChatBefore(i)
        if (typeof localChat !== "undefined") {
            localChat.dropCourseChat(i)
            if (chats[i].id) localChat.deleteChatRecord(chats[i].id)
        }
        // replace the entry entirely so indexes stay stable within the session
        const next = chats.slice()
        next[i] = {deleted: true, title: ""}
        chats = next
    }
    function leaveChatBefore(i) {
        // switch to the latest other live user chat, or a fresh one, BEFORE replacing
        for (let j = chats.length - 1; j >= 0; j--) {
            if (j !== i && !chats[j].deleted && !chats[j].archived && chats[j].messages) {
                selectChat(j)
                return
            }
        }
        newChat()
    }
    function toast(text) { notice.text = text; notify.restart() }
    function addLibraryToShelf(path) {
        shelfOpen = true
        if (shelfPanel) shelfPanel.addPath(path)
    }
    function attachPdf(url) {
        dialog = ""
        conversation.openPdfFor(url)
    }
    function attachFile(url) {
        dialog = ""
        conversation.attachFiles([url])
    }
    function toggleNav() {
        navToggledManually = true
        showNav = !showNav
    }
    onWidthChanged: {
        if (width < 960) showNav = false
        else if (!navToggledManually) showNav = true
    }
    property bool navToggledManually: false
    Shortcut { sequence: "Ctrl+N"; onActivated: app.newChat() }
    Shortcut { sequence: "Ctrl+K"; onActivated: app.dialog = "search" }
    Shortcut { sequence: "Ctrl+B"; onActivated: app.toggleNav() }
    Shortcut { sequence: "Ctrl+,"; onActivated: app.dialog = "settings" }
    onDialogChanged: {
        if (dialog !== "manage" && conversation.summarySource >= 0) conversation.cancelSummary()
    }
    Shortcut { sequence: "Escape"; onActivated: { if (app.dialog !== "") app.dialog = ""; else app.leaveMemory() } }

    Sidebar {
        id: navigation
        anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
        width: app.showNav ? app.effectiveSideWidth : 0
        visible: width > 0
        clip: true
    }
    Item {
        anchors { left: navigation.right; top: parent.top; right: parent.right; bottom: parent.bottom }
        Item {
            id: bar
            height: 70
            anchors { top: parent.top; left: parent.left; right: parent.right }
            RowLayout {
                anchors { fill: parent; leftMargin: 18; rightMargin: 21 }
                spacing: 12
                Btn { symbol: "panel-left"; iconSize: 19; tip: "Toggle sidebar   Ctrl+B"; ink: app.muted; onClicked: app.toggleNav() }
                Rectangle { visible: bar.width > 660; implicitWidth: 1; implicitHeight: 19; color: app.line }
                Btn {
                    objectName: "memoryBackToChat"
                    visible: app.memoryActive
                    symbol: "arrow-left"; ink: app.muted; iconSize: 17
                    tip: "Back to chat   Esc"
                    onClicked: app.leaveMemory()
                }
                Txt {
                    text: app.memoryActive ? "Memory" : app.chat.title; weight: Font.DemiBold; size: 15
                    Layout.fillWidth: true; elide: Text.ElideRight
                }
                Rectangle {
                    visible: app.live && !models.ready
                    implicitWidth: 7; implicitHeight: 7; radius: 4; color: "#CD8A39"
                }
                ContextRing { Layout.alignment: Qt.AlignVCenter }
                Btn {
                    objectName: "modelPicker"
                    text: app.memoryActive ? models.memory.model : models.model
                    start: true; Layout.maximumWidth: bar.width * 0.37
                    size: 13; pad: 4; trailing: "chevron-down"; gap: 6
                    tip: (app.memoryActive
                          ? (models.providers[models.memory.index] || models.provider).name + " · " + models.memory.model
                          : models.provider.name + " · " + models.model)
                    onClicked: app.dialog = "settings"
                }
                Btn {
                    objectName: "shelfToggle"
                    visible: !app.memoryActive && app.live && !!localChat.courseMemory && conversation.courseEnabled()
                    symbol: "book-open"; ink: app.shelfOpen ? app.green : app.muted; iconSize: 18
                    tip: "Course material for this chat"
                    onClicked: app.shelfOpen = !app.shelfOpen
                }
                Rectangle { implicitWidth: 1; implicitHeight: 19; color: app.line }
                Btn {
                    objectName: "themeToggle"
                    symbol: app.dark ? "sun" : "moon"; ink: app.muted; iconSize: 19
                    tip: app.dark ? "Switch to light mode" : "Switch to dark mode"
                    onClicked: app.dark = !app.dark
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: app.line }
        }
        Conversation {
            id: conversation
            anchors { left: parent.left; top: bar.bottom; bottom: parent.bottom
                      right: shelfDock.docked ? shelfDock.left : parent.right }
            visible: !app.memoryActive
        }
        CourseShelf {
            id: shelfDock
            objectName: "courseShelfPanel"
            readonly property bool narrowMode: app.width < 900
            readonly property bool docked: app.shelfOpen && !narrowMode && !app.memoryActive
            anchors { right: parent.right; top: bar.bottom; bottom: parent.bottom }
            width: docked ? app.effectiveShelfWidth : (narrowMode && app.shelfOpen && !app.memoryActive ? parent.width : 0)
            visible: width > 0
            narrow: narrowMode
            open: app.shelfOpen
            attachHandler: item => conversation.attachShelfPage(item)
            onCloseRequested: app.shelfOpen = false
            Component.onCompleted: app.shelfPanel = shelfDock
        }
        MouseArea {
            // sidebar right-edge drag handle: HoverHandler-free plain MouseArea
            // is fine here — nothing inside it competes for the hover
            id: sideHandle
            objectName: "sidebarResizeHandle"
            visible: navigation.visible
            width: 7
            anchors { left: navigation.right; leftMargin: -3; top: parent.top; bottom: parent.bottom }
            cursorShape: Qt.SizeHorCursor
            hoverEnabled: true
            z: 5
            property real grabX: 0
            property real startW: 0
            onPressed: m => { grabX = mapToItem(app.contentItem, m.x, m.y).x; startW = navigation.width }
            onPositionChanged: m => {
                if (!pressed) return
                const pos = mapToItem(app.contentItem, m.x, m.y).x
                preferences.sidebarWidth = app.clampSidebar(startW + pos - grabX)
            }
            onDoubleClicked: preferences.sidebarWidth = 0
            Rectangle {
                anchors { horizontalCenter: parent.horizontalCenter; top: parent.top; bottom: parent.bottom }
                width: sideHandle.pressed ? 3 : 1
                color: (sideHandle.containsMouse || sideHandle.pressed) ? app.green : "transparent"
            }
        }
        MouseArea {
            id: shelfHandle
            objectName: "shelfResizeHandle"
            visible: shelfDock.docked
            width: 7
            anchors { right: shelfDock.left; rightMargin: -3; top: parent.top; bottom: parent.bottom }
            cursorShape: Qt.SizeHorCursor
            hoverEnabled: true
            z: 5
            property real grabX: 0
            property real startW: 0
            onPressed: m => { grabX = mapToItem(app.contentItem, m.x, m.y).x; startW = shelfDock.width }
            onPositionChanged: m => {
                if (!pressed) return
                const pos = mapToItem(app.contentItem, m.x, m.y).x
                preferences.shelfWidth = app.clampShelf(startW + grabX - pos)
            }
            onDoubleClicked: preferences.shelfWidth = 0
            Rectangle {
                anchors { horizontalCenter: parent.horizontalCenter; top: parent.top; bottom: parent.bottom }
                width: shelfHandle.pressed ? 3 : 1
                color: (shelfHandle.containsMouse || shelfHandle.pressed) ? app.green : "transparent"
            }
        }
        Loader {
            id: memoryLoader
            anchors { left: parent.left; right: parent.right; top: bar.bottom; bottom: parent.bottom }
            active: false
            visible: app.memoryActive
            sourceComponent: memoryPanelComponent
        }
        Component {
            id: memoryPanelComponent
            MemoryPanel {
                id: memoryWorkspace
                objectName: "memoryWorkspace"
                anchors.fill: parent
            }
        }
    }
    PreviewDialog {}
    Rectangle {
        visible: notify.running
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom; anchors.bottomMargin: 26
        height: 42; width: notice.width + 38; radius: 12; color: app.ink
        Txt { id: notice; anchors.centerIn: parent; color: app.color; size: 13 }
        Timer { id: notify; interval: 2600 }
    }
}
