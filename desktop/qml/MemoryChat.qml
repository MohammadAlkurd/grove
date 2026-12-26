import QtQuick
import QtQuick.Controls.Basic

Item {
    id: chat
    readonly property var store: app.modelSettings
    readonly property var organizer: (typeof localChat === "undefined" || !localChat) ? null : localChat.organizer
    readonly property var sessionState: organizer ? organizer.state : ({messages: [], busy: false, proposal: [], error: "", trace: [], revising: false, validationError: "", finalOnly: false})
    readonly property bool useShared: store.prefs.shared || !store.prefs.memory
    readonly property var sessionProvider: useShared ? store.provider : (store.providers[store.memory.index] || store.provider)
    readonly property string sessionModel: useShared ? store.model : (store.memory.model || store.model)
    readonly property bool sessionNativeTools: useShared ? store.nativeTools : store.nativeToolsFor(chat.sessionProvider, chat.sessionModel)
    readonly property int columnWidth: Math.min(800, width - 56)
    property string editRestore: ""
    property real busySince: 0
    property int busyElapsed: 0
    readonly property string busyLabel: {
        if (!sessionState.busy) return ""
        const secs = busyElapsed
        const phase = organizer && organizer.phase === "receiving" ? "Receiving reply" : "Waiting for the model"
        const base = organizer && organizer.phase === "format"
            ? "Correcting response format"
            : sessionState.revising
            ? "Revising proposal… " + sessionState.validationError
            : sessionState.finalOnly
                ? "Using opened memory"
                : sessionState.trace.length > 1
                    ? phase + "… opened " + sessionState.trace.join(" → ")
                    : phase + "…"
        return base + " · " + secs + "s"
    }
    onSessionStateChanged: {
        if (sessionState.busy && busySince === 0) {
            busySince = Date.now()
            busyElapsed = 0
        } else if (!sessionState.busy) {
            busySince = 0
            busyElapsed = 0
        }
    }
    Timer {
        interval: 500
        running: chat.sessionState.busy
        repeat: true
        onTriggered: if (chat.busySince) chat.busyElapsed = Math.floor((Date.now() - chat.busySince) / 1000)
    }

    function clearComposer() { editor.clear() }

    function send() {
        if (!chat.organizer) return
        if (chat.sessionState.busy) {
            chat.organizer.pause()
            return
        }
        const text = editor.text.trim()
        if (!text.length) return
        const before = chat.sessionState.messages.length
        chat.organizer.send(chat.sessionProvider, chat.sessionModel, text, chat.useShared ? store.effort : null, chat.sessionNativeTools)
        if (chat.sessionState.messages.length > before) {
            editor.clear()
        }
    }

    component Note: Txt {
        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 13
        lineHeight: 1.2; textFormat: Text.PlainText
    }

    // ---- message stream ----
    Flickable {
        id: stream
        objectName: "memoryStream"
        anchors { top: parent.top; bottom: errorRow.visible ? errorRow.top : composer.top; left: parent.left; right: parent.right; bottomMargin: 12 }
        contentHeight: messages.height; clip: true
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { width: 5 }
        property bool nearBottom: true
        onContentYChanged: nearBottom = contentY + height >= contentHeight - 90
        function followEnd() {
            if (nearBottom) contentY = Math.max(0, contentHeight - height)
        }
        onContentHeightChanged: Qt.callLater(followEnd)
        Column {
            id: messages
            x: Math.max(28, (stream.width - chat.columnWidth) / 2)
            width: Math.min(chat.columnWidth, stream.width - 56)
            spacing: 18
            topPadding: 22
            bottomPadding: 8

            // ---- empty state ----
            Column {
                visible: chat.sessionState.messages.length === 0
                width: parent.width; spacing: 10
                topPadding: Math.max(30, stream.height * 0.16)
                Mark {
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: 44; height: 44
                }
                Txt {
                    objectName: "memoryChatEmpty"
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: "What should I remember?"
                    font.family: app.serif; size: 26; weight: Font.DemiBold; color: app.ink
                }
                Txt {
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Math.min(parent.width - 40, 460)
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: "Tell Grove what to remember, or ask it to tidy up your notes. You approve every change."
                    color: app.muted; size: 14; lineHeight: 1.25
                }
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: 8; topPadding: 6
                    Repeater {
                        model: [
                            { label: "Remember a preference", seed: "Remember that I prefer concise answers with metric units" },
                            { label: "Organize a course", seed: "Create a folder for my circuits course and note that the midterm is coming up" },
                            { label: "Create a skill", seed: "Create a skill for solving nodal analysis problems step by step" }
                        ]
                        Btn {
                            required property var modelData
                            objectName: "memoryStarter-" + modelData.label.split(" ")[0].toLowerCase()
                            text: modelData.label; size: 12; pad: 8
                            fill: app.inset; ink: app.muted; over: app.hover
                            onClicked: {
                                editor.text = modelData.seed
                                editor.forceActiveFocus()
                                editor.cursorPosition = editor.text.length
                            }
                        }
                    }
                }
                Btn {
                    objectName: "reviewStudySkills"
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: "Review study skills"
                    tip: "Preview skills for reading PDFs, creating exams and checking sources."
                    size: 13; ink: app.green; over: app.hover
                    enabled: !!chat.organizer && !chat.sessionState.busy
                    onClicked: chat.organizer.reviewStudySkills()
                }
                Note {
                    visible: !store.prefs.shared && !store.prefs.memory
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: Math.min(parent.width - 40, 460)
                    horizontalAlignment: Text.AlignHCenter
                    text: "Using the chat model until a memory model is selected in settings."
                    size: 12
                }
            }

            // ---- messages ----
            Repeater {
                model: chat.sessionState.messages
                Item {
                    id: turn
                    required property var modelData
                    required property int index
                    width: parent.width
                    height: (isUser ? userBubble.height : isStatus ? statusLine.height : assistantRow.height) + 4
                    readonly property bool isUser: modelData.role === "user"
                    readonly property bool isStatus: modelData.role === "status"

                    // user bubble, right aligned
                    Rectangle {
                        id: userBubble
                        objectName: turn.isUser ? "memoryChatUser" : ""
                        visible: turn.isUser
                        anchors.right: parent.right
                        width: Math.min(bubbleText.implicitWidth + 30, parent.width * 0.78)
                        height: bubbleText.implicitHeight + 20
                        radius: 16
                        color: app.mint
                        Txt {
                            id: bubbleText
                            x: 15; y: 10; width: parent.width - 30
                            wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: turn.modelData.text; size: 15; color: app.ink
                            lineHeight: 1.25
                        }
                    }

                    // status line
                    Txt {
                        id: statusLine
                        visible: turn.isStatus
                        width: parent.width; size: 12; color: app.muted; font.italic: true
                        wrapMode: Text.Wrap
                        text: turn.modelData.text; textFormat: Text.PlainText
                    }

                    // assistant turn
                    Row {
                        id: assistantRow
                        visible: !turn.isUser && !turn.isStatus
                        width: parent.width; spacing: 10
                        height: assistantColumn.height + 6
                        Mark { width: 22; height: 22 }
                        Column {
                            id: assistantColumn
                            property bool stepsOpen: false
                            width: parent.width - 32; spacing: 5
                            height: childrenRect.height
                            Item {
                                // zero added height: the steps chip shares the
                                // header line, so idle geometry is unchanged
                                width: parent.width
                                height: agentLabel.implicitHeight
                                Txt {
                                    id: agentLabel
                                    text: "Memory agent"
                                    size: 12; weight: Font.DemiBold; color: app.green
                                }
                                Btn {
                                    objectName: "invocationGroupToggle"
                                    visible: !!(turn.modelData.invocations || []).length
                                    anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                                    height: agentLabel.implicitHeight; size: 11; pad: 5; gap: 4; iconSize: 11
                                    text: (turn.modelData.invocations || []).length
                                          + ((turn.modelData.invocations || []).length === 1 ? " step" : " steps")
                                    trailing: assistantColumn.stepsOpen ? "chevron-down" : "chevron-right"
                                    ink: app.green; fill: assistantColumn.stepsOpen ? app.mint : "transparent"
                                    onClicked: assistantColumn.stepsOpen = !assistantColumn.stepsOpen
                                }
                            }
                            InvocationList {
                                visible: assistantColumn.stepsOpen && !!(turn.modelData.invocations || []).length
                                width: parent.width
                                entries: turn.modelData.invocations || []
                            }
                            ThinkingPanel {
                                visible: !(turn.modelData.invocations || []).length
                                width: parent.width
                                content: turn.modelData.thinking || ''
                            }
                            TextEdit {
                                objectName: "memoryChatReply"
                                width: parent.width
                                text: turn.modelData.text
                                readOnly: true; selectByMouse: true
                                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                                font.family: app.sans; font.pixelSize: 15
                                color: app.ink
                            }
                            // per-turn visited trail
                            Row {
                                visible: turn.modelData.trace && turn.modelData.trace.length > 0
                                width: parent.width
                                spacing: 5
                                Glyph {
                                    name: "waypoints"; size: 13; tint: app.muted
                                    anchors.verticalCenter: parent.verticalCenter
                                }
                                Txt {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: Math.min(parent.parent.width - 20, implicitWidth)
                                    elide: Text.ElideRight; textFormat: Text.PlainText
                                    text: "Opened " + turn.modelData.trace.join(" → ")
                                    color: app.muted; size: 11
                                }
                            }
                        }
                    }
                }
            }

            // ---- inline proposal card ----
            Rectangle {
                visible: chat.sessionState.proposal.length > 0
                width: parent.width; radius: 14
                color: app.dark ? "#1B2A23" : "#EDF5EF"
                border.color: app.dark ? "#2E4A3C" : "#CBE0D2"
                height: proposalColumn.height + 24
                objectName: "memoryProposalCard"
                Column {
                    id: proposalColumn
                    x: 14; y: 12; width: parent.width - 28; spacing: 8
                    Row {
                        spacing: 7
                        Glyph { name: "square-pen"; size: 15; tint: app.green; anchors.verticalCenter: parent.verticalCenter }
                        Txt {
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Save to memory?"
                            weight: Font.DemiBold; size: 14
                        }
                    }
                    Repeater {
                        model: chat.sessionState.proposal
                        Column {
                            required property var modelData
                            width: parent.width; spacing: 1
                            Txt {
                                width: parent.width; wrapMode: Text.Wrap
                                text: modelData.label; size: 13; weight: Font.DemiBold
                                textFormat: Text.PlainText
                            }
                            Txt {
                                visible: !!modelData.before
                                width: parent.width; wrapMode: Text.Wrap
                                text: "Before: " + modelData.before; size: 12; color: app.muted; textFormat: Text.PlainText
                            }
                            Txt {
                                width: parent.width; wrapMode: Text.Wrap
                                text: "After: " + modelData.after; size: 12; color: app.ink; textFormat: Text.PlainText
                            }
                        }
                    }
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; size: 12; color: app.muted
                        text: "Reply in the chat to revise these changes before applying."
                    }
                    Row {
                        spacing: 8; topPadding: 2
                        Btn {
                            objectName: "approveMemoryProposal"
                            text: "Apply"; fill: app.green; ink: app.accentText; over: app.pressedGreen
                            weight: Font.DemiBold
                            enabled: !chat.sessionState.busy
                            onClicked: if (chat.organizer) chat.organizer.approve()
                        }
                        Btn {
                            objectName: "discardMemoryProposal"
                            text: "Discard"; ink: app.sine
                            enabled: !chat.sessionState.busy
                            onClicked: if (chat.organizer) chat.organizer.discard()
                        }
                    }
                }
            }

            // ---- live per-dispatch activity while the model works ----
            InvocationList {
                visible: chat.sessionState.busy || chat.sessionState.paused || (!!chat.sessionState.error && entries.length > 0)
                width: parent.width
                collapseCompleted: true
                entries: chat.organizer ? chat.organizer.invocations : []
            }

            // ---- working / revising indicator ----
            Row {
                visible: chat.sessionState.busy
                width: parent.width
                spacing: 7
                Glyph { name: "waypoints"; size: 14; tint: app.green; anchors.verticalCenter: parent.verticalCenter }
                Txt {
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.min(parent.parent.width - 24, implicitWidth)
                    elide: Text.ElideRight; textFormat: Text.PlainText
                    text: chat.busyLabel
                    color: app.muted; size: 13
                }
            }

            // ---- staged plan checklist ----
            Column {
                visible: (chat.sessionState.tasks || []).length > 0
                width: parent.width
                spacing: 5
                property bool open: chat.sessionState.busy
                readonly property int doneCount: (chat.sessionState.tasks || []).filter(t => t.status === "done").length
                Row {
                    spacing: 7
                    Btn {
                        objectName: "memoryPlanToggle"
                        symbol: parent.parent.open ? "chevron-down" : "chevron-right"
                        iconSize: 13; size: 13; gap: 6; pad: 8; height: 28
                        text: "Plan · " + parent.parent.doneCount + "/" + (chat.sessionState.tasks || []).length
                              + (chat.sessionState.stagedCount ? " · " + chat.sessionState.stagedCount + " staged" : "")
                        fill: app.inset; ink: app.muted
                        onClicked: parent.parent.open = !parent.parent.open
                    }
                }
                Repeater {
                    model: parent.open ? (chat.sessionState.tasks || []) : []
                    Row {
                        required property var modelData
                        spacing: 7; leftPadding: 10
                        Glyph {
                            size: 13; anchors.verticalCenter: parent.verticalCenter
                            name: modelData.status === "done" ? "check" : (chat.sessionState.current || []).indexOf(modelData.id) >= 0 ? "arrow-right" : "ellipsis"
                            tint: modelData.status === "done" ? app.green : (chat.sessionState.current || []).indexOf(modelData.id) >= 0 ? app.green : app.muted
                        }
                        Txt {
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(parent.parent.width - 40, implicitWidth)
                            elide: Text.ElideRight; textFormat: Text.PlainText
                            text: modelData.id + " · " + modelData.title
                            size: 13
                            color: modelData.status === "done" ? app.muted : app.ink
                            font.strikeout: modelData.status === "done"
                        }
                    }
                }
                Txt {
                    visible: !!chat.sessionState.lastResultText
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    leftPadding: 10
                    text: chat.sessionState.lastResultText || ""
                    size: 12; color: app.muted
                }
                Txt {
                    visible: !!(chat.sessionState.handoff && chat.sessionState.handoff.summary)
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    leftPadding: 10
                    text: chat.sessionState.handoff ? chat.sessionState.handoff.summary + (chat.sessionState.handoff.next ? ", next: " + chat.sessionState.handoff.next : "") : ""
                    size: 12; color: app.muted
                }
            }
            Item { width: 1; height: 2 }
        }
    }

    // ---- composer ----
    Rectangle {
        id: composer
        anchors { horizontalCenter: parent.horizontalCenter; bottom: footer.top; bottomMargin: 8 }
        width: Math.min(chat.columnWidth, parent.width - 56)
        height: composeColumn.implicitHeight + 22
        color: app.surface
        radius: 18; border.color: editor.activeFocus ? "#78A392" : app.edge
        Column {
            id: composeColumn
            x: 13; y: 11; width: parent.width - 26; spacing: 8
            ScrollView {
                width: parent.width; height: Math.max(38, Math.min(120, editor.contentHeight + 10))
                clip: true
                TextArea {
                    id: editor
                    objectName: "memoryChatComposer"
                    font.family: app.sans; font.pixelSize: 15
                    wrapMode: TextEdit.Wrap
                    color: app.ink; placeholderTextColor: app.muted
                    placeholderText: chat.sessionState.paused ? "Type a correction to continue the paused plan…" : "Ask for a change…"
                    leftPadding: 6; topPadding: 5; background: null
                    Keys.onPressed: event => {
                        if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !(event.modifiers & Qt.ShiftModifier)) {
                            event.accepted = true; chat.send()
                        }
                    }
                }
            }
            Row {
                width: parent.width; spacing: 8
                Txt {
                    width: parent.width - sendButton.width - 8
                    anchors.verticalCenter: parent.verticalCenter
                    elide: Text.ElideRight; textFormat: Text.PlainText
                    text: (chat.sessionProvider.cloud ? "Cloud" : "Local") + " · " + chat.sessionModel
                    color: app.muted; size: 11
                }
                Btn {
                    id: sendButton
                    objectName: "memoryChatSend"
                    symbol: chat.sessionState.busy ? "pause" : "send-horizontal"
                    iconSize: 17; ink: app.accentText; fill: app.green; over: app.pressedGreen
                    implicitHeight: 30; implicitWidth: 40; curve: 10
                    tip: chat.sessionState.busy ? "Pause for a correction" : "Send   Enter"
                    enabled: !!chat.organizer && (chat.sessionState.busy || editor.text.trim().length > 0)
                    onClicked: chat.send()
                }
            }
        }
    }

    JumpToEnd {
        objectName: "memoryJumpEnd"
        viewport: stream
        anchors { right: stream.right; bottom: stream.bottom; rightMargin: 14; bottomMargin: 6 }
        onJumping: stream.nearBottom = true
    }

    // ---- paused indicator: the plan is suspended pending a typed correction ----
    Row {
        visible: !!chat.sessionState.paused
        anchors { horizontalCenter: parent.horizontalCenter; bottom: composer.top; bottomMargin: 6 }
        width: Math.min(chat.columnWidth, parent.width - 56)
        spacing: 7
        Glyph { name: "pause"; size: 13; tint: app.sine; anchors.verticalCenter: parent.verticalCenter }
        Txt {
            objectName: "memoryPausedLabel"
            anchors.verticalCenter: parent.verticalCenter
            text: "Paused. Correct or adjust the request below to resume"
            color: app.sine; size: 12; textFormat: Text.PlainText
        }
    }

    // ---- in-session error adjacent to composer ----
    Row {
        id: errorRow
        visible: !!chat.sessionState.error
        anchors { horizontalCenter: parent.horizontalCenter; bottom: composer.top; bottomMargin: 6 }
        width: Math.min(chat.columnWidth, parent.width - 56)
        spacing: 8
        Txt {
            objectName: "memoryChatError"
            width: parent.width - actions.width - 8
            wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: chat.sessionState.error; color: app.sine; size: 12
        }
        Row {
            id: actions
            spacing: 8
            Btn {
                objectName: "memoryChatRetry"
                visible: !!chat.sessionState.retryable
                text: "Retry"; size: 12
                onClicked: chat.organizer.resume(chat.sessionProvider, chat.sessionModel,
                    chat.useShared ? store.effort : null)
            }
            Btn {
                objectName: "memoryChatEditRequest"
                visible: !!chat.sessionState.error
                text: "Edit request"; size: 12
                onClicked: {
                    const msgs = chat.sessionState.messages
                    for (let i = msgs.length - 1; i >= 0; i--) {
                        if (msgs[i].role === "user") {
                            editor.text = msgs[i].text
                            editor.forceActiveFocus()
                            editor.cursorPosition = editor.text.length
                            break
                        }
                    }
                }
            }
        }
    }

    // ---- slim disclosure footer ----
    Txt {
        id: footer
        anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: 7 }
        width: Math.min(chat.columnWidth, parent.width - 56)
        horizontalAlignment: Text.AlignHCenter
        elide: Text.ElideRight; textFormat: Text.PlainText
        text: "You approve every change."
        color: app.muted; size: 11
    }
}
