import QtQuick
import QtQuick.Controls.Basic

Item {
    id: panel
    property string tab: "chat"
    readonly property bool graphFull: tab === "graph" && graphView.full
    property var activityItems: []
    property string activityError: ""
    property int undoConfirm: -1
    property bool confirmingNew: false
    readonly property bool busy: pins.dirty || pins.proposing || pins.reviewing
    readonly property string problem: typeof localChat === "undefined" ? "" : localChat.memoryProblem()
    readonly property var organizer: typeof localChat === "undefined" ? null : localChat.organizer
    readonly property bool active: visible

    function refreshActivity() {
        if (typeof localChat === "undefined") return
        activityItems = localChat.memoryHistory()
        undoConfirm = -1
    }
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onMemoryChanged() {
            if (panel.active) panel.refreshActivity()
        }
    }
    onActiveChanged: {
        if (!active) return
        refreshActivity()
        if (tab === "graph") graphView.refresh()
    }
    function openTab(name) {
        confirmingNew = false
        if (tab === name) return
        if (busy && tab === "pinned") return
        tab = name
        undoConfirm = -1
        if (name === "pinned") pins.load()
        if (name === "activity") refreshActivity()
        if (name === "graph") graphView.refresh()
    }

    component Note: Txt {
        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 13
        lineHeight: 1.2; textFormat: Text.PlainText
    }

    // ---- header ----
    Item {
        id: header
        anchors { top: parent.top; left: parent.left; right: parent.right }
        height: 54
        Row {
            anchors { left: parent.left; leftMargin: 22; verticalCenter: parent.verticalCenter }
            spacing: 4
            Repeater {
                model: [
                    { key: "chat", label: "Chat", icon: "messages-square" },
                    { key: "graph", label: "Graph", icon: "waypoints" },
                    { key: "pinned", label: "Pinned", icon: "pin" },
                    { key: "activity", label: "Activity", icon: "list-tree" }
                ]
                Item {
                    required property int index
                    required property var modelData
                    width: tabBtn.width; height: 40
                    Btn {
                        id: tabBtn
                        objectName: "memoryTab-" + modelData.key
                        text: modelData.label; size: 14; symbol: modelData.icon; iconSize: 16; gap: 7
                        ink: panel.tab === modelData.key ? app.green : app.muted
                        enabled: !panel.busy || panel.tab === modelData.key
                        onClicked: panel.openTab(modelData.key)
                    }
                    Rectangle {
                        anchors { bottom: parent.bottom; horizontalCenter: parent.horizontalCenter }
                        width: panel.tab === modelData.key ? tabBtn.width - 16 : 0
                        height: 2; radius: 1; color: app.green
                        Behavior on width { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                    }
                }
            }
        }
        Row {
            anchors { right: parent.right; rightMargin: 22; verticalCenter: parent.verticalCenter }
            spacing: 8
            Txt {
                visible: panel.busy && panel.tab === "pinned"
                anchors.verticalCenter: parent.verticalCenter
                text: "Finish or discard the pending edit to switch views"
                color: app.muted; size: 12
            }
            Btn {
                objectName: "newMemorySession"
                size: 13; symbol: "plus"; iconSize: 15; gap: 6
                text: panel.confirmingNew ? "Confirm new session" : "New session"
                ink: panel.confirmingNew ? app.accentText : app.green
                fill: panel.confirmingNew ? app.sine : "transparent"
                tip: "Start over: clears this conversation and any pending proposal. Approved memory is kept."
                onClicked: {
                    const pending = panel.organizer && panel.organizer.state.proposal.length > 0
                    if (pending && !panel.confirmingNew) {
                        panel.confirmingNew = true
                        return
                    }
                    panel.confirmingNew = false
                    if (panel.organizer) panel.organizer.reset()
                    chatPage.clearComposer()
                }
            }
        }
        Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: app.line }
    }

    Note {
        visible: !!panel.problem
        anchors { top: header.bottom; left: parent.left; right: parent.right; margins: 22 }
        height: visible ? implicitHeight + 8 : 0
        text: panel.problem; color: app.sine
        topPadding: 8; leftPadding: 22; rightPadding: 22
    }

    // ---- chat tab: fills everything below header, composer anchored inside ----
    MemoryChat {
        id: chatPage
        anchors { top: header.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: panel.tab === "chat"
    }

    // ---- other tabs: centered scrolling viewport ----
    Flickable {
        anchors { top: header.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
        visible: panel.tab !== "chat"
        contentHeight: pageColumn.height + 30
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { width: 5 }
        Column {
            id: pageColumn
            x: Math.max(20, (parent.width - width) / 2)
            y: 14
            width: panel.tab === "graph"
                ? Math.min(panel.width - 30, 1080)
                : Math.min(panel.width - 60, 760)
            spacing: 12

            PinnedMemory {
                id: pins
                width: parent.width
                visible: panel.tab === "pinned"
            }

            MemoryGraph {
                id: graphView
                objectName: "memoryGraphView"
                width: parent.width
                viewportHeight: panel.height - header.height - 40
                visible: panel.tab === "graph"
            }

            Column {
                visible: panel.tab === "activity"
                width: parent.width; spacing: 8
                Note {
                    visible: panel.activityItems.length === 0
                    text: "No memory changes yet."
                }
                Note {
                    visible: panel.activityItems.length > 0
                    text: "History stays on this device as plain local records; clearing a note does not purge its history."
                }
                Note {
                    visible: !!panel.activityError
                    text: panel.activityError; color: app.sine
                }
                Repeater {
                    model: panel.activityItems
                    Rectangle {
                        id: activityRow
                        required property var modelData
                        required property int index
                        width: parent.width; radius: 9
                        color: app.inset; border.color: app.line
                        height: activityColumn.height + 16
                        objectName: "activity" + index
                        property bool expanded: false
                        Column {
                            id: activityColumn
                            x: 12; y: 8; width: parent.width - 24; spacing: 5
                            Row {
                                width: parent.width; spacing: 8
                                Column {
                                    width: parent.width - undoBtn.width - 8
                                    spacing: 2
                                    Txt {
                                        width: parent.width; elide: Text.ElideRight
                                        text: activityRow.modelData.summary; weight: Font.DemiBold; size: 14
                                    }
                                    Txt {
                                        width: parent.width; elide: Text.ElideRight
                                        text: activityRow.modelData.createdAt.replace("T", " ").slice(0, 19) + " UTC · "
                                            + (activityRow.modelData.author === "agent-approved"
                                                ? "agent-approved · " + (activityRow.modelData.model || "unknown model")
                                                : activityRow.modelData.author)
                                            + (activityRow.modelData.reverts ? " · undo" : "")
                                        color: app.muted; size: 12
                                    }
                                }
                                Btn {
                                    id: undoBtn
                                    objectName: "undo" + index
                                    visible: activityRow.modelData.canUndo
                                    size: 12
                                    text: panel.undoConfirm === index ? "Confirm undo" : "Undo"
                                    ink: panel.undoConfirm === index ? app.accentText : app.sine
                                    fill: panel.undoConfirm === index ? app.sine : "transparent"
                                    onClicked: {
                                        if (panel.undoConfirm !== index) {
                                            panel.undoConfirm = index
                                            return
                                        }
                                        panel.undoConfirm = -1
                                        const error = localChat.undoMemory(activityRow.modelData.id)
                                        panel.activityError = error || ""
                                        if (!error) app.toast("Memory change undone")
                                        panel.refreshActivity()
                                    }
                                }
                            }
                            Btn {
                                objectName: "activityExpand" + index
                                size: 12; start: true
                                text: activityRow.expanded ? "Hide details" : "Details"
                                onClicked: activityRow.expanded = !activityRow.expanded
                            }
                            Column {
                                visible: activityRow.expanded
                                width: parent.width; spacing: 6
                                Repeater {
                                    model: activityRow.modelData.changes
                                    Column {
                                        required property var modelData
                                        width: parent.width; spacing: 2
                                        Txt { text: modelData.title; weight: Font.DemiBold; size: 13 }
                                        Txt {
                                            width: parent.width; wrapMode: Text.Wrap; size: 12; color: app.muted
                                            textFormat: Text.PlainText
                                            text: "Before: " + (modelData.before || "(empty)")
                                        }
                                        Txt {
                                            width: parent.width; wrapMode: Text.Wrap; size: 12; color: app.ink
                                            textFormat: Text.PlainText
                                            text: "After: " + (modelData.after || "(removed)")
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
