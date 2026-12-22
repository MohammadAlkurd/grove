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
    }
    property alias dark: preferences.dark
    property alias intensity: preferences.intensity
    property var sessionOverride: null
    ModelSettings { id: models; overrideSelection: app.sessionOverride }
    property alias modelSettings: models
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
    readonly property int contextWidth: width >= 1450 ? 326 : 296
    property bool showNav: width >= 960
    property bool showContext: width >= 1220
    property int angle: 60
    property string dialog: ""
    property int documentIndex: 0
    property int memoryIndex: 1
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
    Component.onCompleted: if (typeof localChat !== "undefined") newChat()
    readonly property bool localOnly: !models.provider.cloud
    property int current: 0
    property var chats: [
        { title: "The unit circle", subject: "Trigonometry", question: "How do sine and cosine relate to the unit circle?", pinned: true },
        { title: "Limits and continuity", subject: "Calculus", question: "Can a function have a limit at a hole?", reply: "Yes. A limit describes what happens as you approach a point, even if the function has no value there. Imagine a straight line with a single point erased. What height do you approach from either side?", pinned: true },
        { title: "Binary search trees", subject: "Computer science", question: "Why does the order of insertion matter?", reply: "The first value becomes the root. Insert 2, 1, 3 and you have two short branches. Insert 1, 2, 3 instead and you get a chain. Which tree takes fewer comparisons to find 3?" },
        { title: "Vectors in 3D", subject: "Linear algebra", question: "How do I visualize a dot product?", reply: "Picture the shadow one arrow casts onto another. The dot product is that signed projection times the length of the second arrow. What happens when they are perpendicular?" },
        { title: "Probability distributions", subject: "Statistics", question: "What is a probability distribution?", reply: "It tells you how likely the possible outcomes are. Start with two fair coins: how many ways can you get exactly one head?" },
        { title: "Modular arithmetic", subject: "Discrete math", question: "What does congruent mean here?", reply: "Two numbers are congruent modulo 5 if they leave the same remainder when divided by 5. For example, 7 and 12 both leave 2. Can you name another number in this group?" },
        { title: "Newton’s laws of motion", subject: "Physics", question: "Why does a skateboard roll backward when I jump forward?", reply: "Your feet push the board backward and the board pushes you forward. The forces are equal in magnitude, but the masses differ. Which object accelerates more?" }
    ]
    readonly property var chat: chats[current]
    property var docs: [
        { title: "Precalculus", meta: "Chapter 5 · p. 412", label: "PRECALCULUS", color: "#224F60", accent: "#9ADACB", body: "A unit circle is a circle of radius 1 centered at the origin. For an angle θ in standard position, the point where its terminal side intersects the circle has coordinates (cos θ, sin θ).", note: "At 60 degrees, the point lies in the first quadrant. Both coordinates are positive." },
        { title: "Trig lecture notes", meta: "Lecture 7 · Slide 12", label: "TRIGONOMETRY", color: "#E8AD76", accent: "#802F1E", body: "A point on the unit circle starts at (1, 0). As the angle increases, the point moves counterclockwise. The horizontal coordinate gives cosine and the vertical coordinate gives sine.", note: "At a quarter turn, the point reaches (0, 1). Try a half turn and predict the result." }
    ]
    property var goals: ["Convert degrees to radians", "Identify the four quadrants", "Plot points on a circle", "Relate sine to cosine", "Review special angles"]
    property var done: [true,true,true,false,false]
    readonly property int completed: done.filter(x => x).length
    property var topics: [
        ["Trigonometry","The study of angles and the relationships between the sides of triangles."],
        ["Unit circle","A circle centered at (0, 0) with radius 1. An angle picks a point whose coordinates are cosine and sine."],
        ["Cosine","The horizontal coordinate of a point on the unit circle. Its value is 1 at 0 degrees."],
        ["Sine","The vertical coordinate of a point on the unit circle. Its value is 1 at 90 degrees."]
    ]
    function updateChat(values, index = current) {
        const next = chats.slice()
        next[index] = Object.assign({}, next[index], values)
        chats = next
    }
    property bool memoryActive: false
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
        if (i === current) return
        conversation.saveState()
        current = i
        conversation.restoreState()
    }
    function newChat() {
        chats = chats.concat({title:"New chat", subject:"General", messages:[], mode:"normal"})
        selectChat(chats.length - 1)
    }
    property int managedIndex: -1
    function manageChat(i) {
        managedIndex = i
        dialog = "manage"
    }
    function renameChat(i, title) {
        title = (title || "").trim().slice(0, 80)
        if (!title || i < 0 || i >= chats.length || chats[i].deleted) return false
        updateChat({title: title}, i)
        return true
    }
    function pinChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        updateChat({pinned: !chats[i].pinned}, i)
    }
    // archives are session-only: archived chats are hidden until restored and never persisted
    function archiveChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted || chats[i].archived) return
        if (pendingChat === i) return  // never archive a generating chat
        if (current === i) leaveChatBefore(i)
        updateChat({archived: true}, i)
    }
    function restoreChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        updateChat({archived: false}, i)
    }
    function deleteChat(i) {
        if (i < 0 || i >= chats.length || chats[i].deleted) return
        if (pendingChat === i) return  // never delete a generating chat
        if (current === i) leaveChatBefore(i)
        if (typeof localChat !== "undefined") localChat.dropCourseChat(i)
        // replace the entry entirely so indexes and the scripted demo stay stable
        const next = chats.slice()
        next[i] = {deleted: true, title: "", subject: ""}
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
    function showDoc(i) { documentIndex = i; dialog = "document" }
    function showTopic(i) { memoryIndex = i; openMemory("graph") }
    function toast(text) { notice.text = text; notify.restart() }
    function toggleContext() {
        if (!showContext && width < 1220) showNav = false
        showContext = !showContext
    }
    function toggleNav() {
        if (!showNav && width < 1220) showContext = false
        showNav = !showNav
    }
    onWidthChanged: {
        if (width < 1220 && showNav && showContext) showContext = false
        if (width < 960) showNav = false
    }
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
        width: app.showNav ? app.sideWidth : 0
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
                Txt { visible: bar.width > 660; text: app.memoryActive ? "Memory" : app.chat.subject; color: app.muted; size: 14 }
                Glyph { visible: bar.width > 660; name: "chevron-right"; size: 14; tint: "#95A19A" }
                Txt {
                    text: app.memoryActive ? "Session" : app.chat.title; weight: Font.DemiBold; size: 15
                    Layout.fillWidth: true; elide: Text.ElideRight
                }
                Rectangle { implicitWidth: 7; implicitHeight: 7; radius: 4; color: app.live && models.ready ? "#329368" : "#CD8A39" }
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
                Rectangle { implicitWidth: 1; implicitHeight: 19; color: app.line }
                Btn {
                    objectName: "themeToggle"
                    symbol: app.dark ? "sun" : "moon"; ink: app.muted; iconSize: 19
                    tip: app.dark ? "Switch to light mode" : "Switch to dark mode"
                    onClicked: app.dark = !app.dark
                }
                Btn {
                    visible: !app.memoryActive
                    symbol: "panel-right"; iconSize: 19; tip: "Study context"
                    ink: app.showContext ? app.green : app.muted
                    fill: app.showContext ? app.mint : "transparent"
                    onClicked: app.toggleContext()
                }
            }
            Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: app.line }
        }
        Conversation {
            id: conversation
            anchors { left: parent.left; right: context.left; top: bar.bottom; bottom: parent.bottom }
            visible: !app.memoryActive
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
        StudyContext {
            id: context
            anchors { right: parent.right; top: bar.bottom; bottom: parent.bottom }
            width: app.showContext && !app.memoryActive ? Math.min(app.contextWidth, app.width * 0.34) : 0
            visible: width > 0
            clip: true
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
