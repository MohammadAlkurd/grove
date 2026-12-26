import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

Item {
    id: pane
    objectName: "conversationPane"
    readonly property int columnWidth: Math.min(800, Math.max(340, width - (width > 810 ? 110 : 60)))
    property string thinkingText: ""
    property var pendingTurn: null
    function saveState() {
        pane.userScrolled()
        app.updateChat({ draft: editor.text, attachments: files.items, scroll: thread.contentY })
        // drafts survive restarts once the chat is real
        if (app.chat.id && (app.chat.messages || []).length) app.persistMeta(app.current)
    }
    function attachFiles(urls) {
        files.attach(urls)
    }
    function attachShelfPage(item) {
        files.items = files.items.concat([item])
    }
    function addToShelf(url) {
        app.shelfOpen = true
        if (app.shelfPanel) app.shelfPanel.addUrl(url)
    }
    function restoreState() {
        pane.userScrolled()
        editor.text = app.chat.draft || ""
        files.items = app.chat.attachments || []
        Qt.callLater(() => thread.contentY = app.chat.scroll || 0)
        editor.forceActiveFocus()
        Qt.callLater(refreshCourse)
        // the context ring measures the active chat's latest turn — reseed it
        // from history so it does not show a different chat's numbers
        const msgs = app.chat.messages || []
        let usage = {}
        for (let j = msgs.length - 1; j >= 0; j--) {
            if (msgs[j].usage && msgs[j].usage.prompt_eval_count) { usage = msgs[j].usage; break }
        }
        app.lastUsage = usage
    }
    function scrollToReply() {
        Qt.callLater(() => thread.contentY = Math.max(0, thread.contentHeight-thread.height))
    }
    property int followIndex: -1
    function beginFollow() {
        followIndex = (app.chat.messages || []).length - 1
        thread.autoFollow = true
        settleTimer.stop()
        Qt.callLater(pane.updateFollow)
    }
    function updateFollow() {
        if (!thread.autoFollow) return
        let bottom = thread.contentHeight
        const row = followIndex >= 0 ? messageRows.itemAt(followIndex) : null
        if (row) bottom = row.mapToItem(thread.contentItem, 0, row.height).y
        const goal = Math.max(0, Math.min(thread.contentHeight - thread.height, bottom - thread.height * 0.5))
        thread.followTo(goal)
    }
    function endFollow() {
        settleTimer.restart()
    }
    function userScrolled() {
        thread.autoFollow = false
        followAnim.stop()
        settleTimer.stop()
    }
    // ---- course memory: per-chat opt-in, provider-scoped consent enforced by the bridge ----
    property var courseInfo: ({})
    property bool courseOpen: false
    property var liveInvocations: []
    property bool mcpOn: false
    property var mcpReview: ({})
    function refreshInvocations() {
        if (app.live) liveInvocations = localChat.turnInvocations()
    }
    function refreshMcpReview() {
        if (app.live) mcpReview = localChat.mcpReview()
    }
    property var liveFiles: []
    function refreshFiles() {
        if (app.live) liveFiles = localChat.turnFiles()
    }
    // course turns show their activity (including the tutor answer's thinking)
    // in the invocation list alone; plain chats with nothing but the answer
    // keep the legacy single thinking panel and no list
    function useInvocationList(entries) {
        if (!entries || entries.length === 0) return false
        // omit the row when the only entry is the answer itself with no thinking
        if (entries.length === 1 && entries[0].label === "Answer" && !entries[0].thinking)
            return false
        return true
    }
    function courseEnabled() {
        return !!(courseInfo && courseInfo.enabled)
    }
    function refreshCourse() {
        if (!app.live || !localChat || !localChat.courseMemory) { courseInfo = {}; return }
        const info = localChat.courseState(app.current) || {}
        info.enabled = !!(info.enabled
            && localChat.courseEnabledFor(app.current, app.modelSettings.provider, app.modelSettings.model))
        courseInfo = info
    }
    function toggleCourse() {
        if (!app.live) return
        const next = !courseEnabled()
        localChat.setCourseEnabled(app.current, next, app.modelSettings.provider, app.modelSettings.model)
        refreshCourse()
        courseOpen = next
    }
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onCourseCaptureChanged() { pane.refreshCourse() }
    }
    Connections {
        target: (typeof localChat === "undefined" || !localChat || !localChat.courseMemory) ? null : localChat.courseMemory
        function onChanged() { pane.refreshCourse(); pane.refreshInvocations() }
    }
    Connections {
        target: app.modelSettings
        function onModelChanged() { pane.refreshCourse() }
        function onProviderChanged() { pane.refreshCourse() }
    }
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onThinkingDelta() { pane.refreshInvocations() }
        function onDelta() { pane.refreshInvocations() }
        function onMcpActivityChanged() { pane.refreshInvocations(); pane.refreshMcpReview() }
    }
    Connections {
        target: app
        function onCurrentChanged() { pane.refreshMcpReview() }
    }
    onVisibleChanged: { if (visible) Qt.callLater(refreshCourse) }
    Timer {
        id: settleTimer
        interval: 400; repeat: false
        onTriggered: thread.autoFollow = false
    }
    NumberAnimation {
        id: followAnim
        target: thread
        property: "contentY"
        duration: 180
        easing.type: Easing.OutCubic
    }
    property string partialQueue: ""
    Timer {
        id: streamCoalesce
        interval: 83
        repeat: true
        onTriggered: {
            if (pane.partialQueue) {
                app.partial += pane.partialQueue
                pane.partialQueue = ""
            } else {
                stop()
            }
        }
    }
    function flushPartial() {
        streamCoalesce.stop()
        if (pane.partialQueue) {
            app.partial += pane.partialQueue
            pane.partialQueue = ""
        }
    }
    function completeReply(error, usage, parts = []) {
        pane.flushPartial()
        const i = app.pendingChat
        if (i < 0) return
        const messages = app.chats[i].messages.slice()
        const empty = !app.partial.trim()
        const limited = usage.done_reason === "length"
        const retryTurn = !error && (limited || empty) ? pendingTurn : null
        if (limited) {
            error = empty && thinkingText ? "The model reached its output limit while thinking."
                                         : "The model reached its output limit."
            if (app.modelSettings.namedEffort)
                error += " Try a lower effort level in the composer, then retry."
            else if (app.modelSettings.options.includes(false) && pendingTurn.think !== false)
                error += " Try turning Thinking off in the composer, then retry."
            else
                error += " Try asking for a shorter answer."
        } else if (!error && empty) {
            error = "The model stopped without returning an answer."
        }
        const turnPics = app.live && typeof localChat !== "undefined" ? localChat.turnImages() : []
        messages.push({mine: false, body: app.partial, thinking: thinkingText,
                       replyImages: turnPics,
                       expanded: liveThinking.expanded, error, usage, parts,
                       courseRecords: (app.live ? localChat.turnRecords() : [])
                           .map(r => ({id: r.id, title: r.title, text: r.text})),
                       files: (app.live ? localChat.turnFiles() : [])
                           .map(f => ({name: f.name, path: f.path, pages: f.pages})),
                       invocations: app.live ? localChat.turnInvocations() : []})
        app.lastError = error
        app.lastUsage = usage
        app.updateChat({messages, retryTurn}, i)
        if (app.chats[i] && app.chats[i].id && typeof localChat !== "undefined") {
            localChat.saveMessages(app.chats[i].id, messages.length - 1, [messages[messages.length - 1]])
            app.touchChat(i)
        }
        app.pendingChat = -1
        app.partial = ""
        pendingTurn = null
        thinkingText = ""
        Qt.callLater(refreshCourse)
        if (app.current === i && thread.autoFollow) {
            Qt.callLater(pane.updateFollow)
            pane.endFollow()
        } else if (app.current === i) {
            // not following: completion replaces the whole message model, so
            // rows recreate and the flickable can clamp contentY mid-reflow.
            // Pin the user's scroll position back once the layout settles.
            const keepY = thread.contentY
            Qt.callLater(() => {
                if (!thread.autoFollow) thread.contentY = keepY
                Qt.callLater(() => { if (!thread.autoFollow) thread.contentY = keepY })
            })
        }
    }
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onThinkingDelta(text) {
            if (pane.summarySource >= 0) return  // summary thinking is never kept or shown
            pane.thinkingText += text
        }
        function onDelta(text) {
            if (pane.summarySource >= 0) { pane.summaryText += text; return }
            pane.partialQueue += text
            if (!streamCoalesce.running)
                streamCoalesce.start()
        }
        function onStreamReset() {
            // a converted tool call superseded the streamed reply: the raw
            // text never stays visible, the re-entered loop answers instead
            streamCoalesce.stop()
            pane.partialQueue = ""
            app.partial = ""
        }
        function onFinished(usage, parts) {
            if (pane.summarySource >= 0) { pane.finishSummary("", usage); return }
            pane.completeReply("", usage, parts)
        }
        function onFailed(error) {
            if (pane.summarySource >= 0) { pane.finishSummary(error, {}); return }
            pane.completeReply(error, {})
        }
        function onFilesChanged() { pane.refreshFiles() }
    }

    // ---- summarize & continue: bounded excerpts to the current model, draft into a NEW chat ----
    property int summarySource: -1
    property string summaryText: ""
    property bool summaryCancelled: false
    function summarize(i) {
        if (summarySource >= 0) return
        if (app.pendingChat !== -1) { app.toast("Wait for the current answer or stop it first."); return }
        if (!app.live || !app.modelSettings.ready) { app.toast("Checking model availability…"); return }
        const msgs = (app.chats[i].messages || [])
        const pairs = []
        for (let j = 1; j < msgs.length; j += 2) {
            if (msgs[j].usage && !msgs[j].error) pairs.push([msgs[j - 1], msgs[j]])
        }
        if (!pairs.length) { app.toast("No successful exchanges to summarize yet."); return }
        // opening pair plus the most recent exchanges, each text capped, omissions marked
        const recent = pairs.slice(-11)
        const chosen = pairs[0] && !recent.includes(pairs[0]) ? [pairs[0]].concat(recent) : recent
        const cap = text => {
            text = (text || "").replace(/\s+/g, " ").trim()
            return text.length > 300 ? text.slice(0, 300) + " …[truncated]" : text
        }
        const excerpts = chosen.map((pair, k) => ({
            exchange: k + 1,
            user: cap(pair[0].caption !== undefined ? pair[0].caption : pair[0].body),
            assistant: cap(pair[1].body)
        }))
        const omitted = pairs.length - chosen.length
        const content = "Chat excerpts as JSON data (" + chosen.length + " of " + pairs.length + " exchanges"
            + (omitted > 0 ? ", " + omitted + " middle exchanges omitted" : "") + "):\n"
            + JSON.stringify(excerpts)
        summarySource = i
        summaryText = ""
        summaryCancelled = false
        app.pendingChat = i  // block regular sends while summarizing
        localChat.send({
            provider: app.modelSettings.provider,
            model: app.modelSettings.model,
            mode: "summary",
            context: "{}",
            messages: [{role: "user", content: content}],
            files: []
        })
    }
    function cancelSummary() {
        if (summarySource < 0 || summaryCancelled) return
        // the kill is asynchronous and math postprocessing can still report success,
        // so state is only cleared when finishSummary receives the final signal
        summaryCancelled = true
        localChat.stop()
    }
    function finishSummary(error, usage) {
        const source = summarySource
        const text = summaryText.trim()
        summarySource = -1
        summaryText = ""
        app.pendingChat = -1
        if (source < 0) return
        if (summaryCancelled) {
            summaryCancelled = false
            return
        }
        if (error || !text || usage.done_reason === "length") {
            app.toast("Summarizing didn't finish. The original chat is unchanged.")
            return
        }
        const mode = app.chats[source].mode || "normal"
        app.newChat()
        app.updateChat({mode: mode, draft: text})
        pane.restoreState()
        app.toast("Handoff draft ready. Review and edit it before sending.")
    }
    function modelTurn(input, question, messages) {
        const snapshot = localChat.snapshotFiles(files.items)
        if (snapshot.error) { app.toast(snapshot.error); return }
        const caption = snapshot.items.filter(f => !f.png).map(f => "[" + f.name + "]").concat(input || []).join("\n")
        const pictures = snapshot.items.filter(f => f.png).map(f => ({name: f.name, source: "data:image/png;base64," + f.png}))
        const modelKey = app.modelSettings.key
        const active = app.chat.activeImages
        const activeLive = !pictures.length && active && active.key === modelKey
            && active.index >= 0 && active.index < messages.length
            && (messages[active.index].pictures || []).length
        let activeHistoryPos = -1
        const history = []
        // A scripted preview never becomes history. A stopped or failed request
        // does: the model sees what was asked and any partial reply, marked unfinished.
        for (let i = 1; i < messages.length; i += 2) {
            if (messages[i].usage && !messages[i].error) {
                if (activeLive && i - 1 === active.index) activeHistoryPos = history.length
                history.push({role: "user", content: messages[i-1].body},
                             {role: "assistant", content: messages[i].body})
            } else if (messages[i].error) {
                const partial = String(messages[i].body || "").slice(0, 1500)
                history.push({role: "user", content: messages[i-1].body},
                             {role: "assistant", content: (partial ? partial + "\n\n" : "")
                                 + "[This reply did not finish: " + String(messages[i].error).slice(0, 160) + "]"})
            }
        }
        const tail = history.slice(-12)
        if (activeLive) {
            const source = messages[active.index]
            const carried = {role: "user", content: source.caption || "Exercise image",
                             images: source.pictures.map(p => p.source.slice(p.source.indexOf(",") + 1))}
            const adjusted = activeHistoryPos - Math.max(0, history.length - tail.length)
            if (activeHistoryPos >= 0 && adjusted >= 0 && adjusted < tail.length) tail[adjusted] = carried
            else tail.unshift(carried)
        }
        const context = {}
        const pins = localChat.pinnedContext(app.mode.key)
        if (Object.keys(pins).length) context.pinnedPreferences = pins
        const turn = {
            provider: app.modelSettings.provider,
            model: app.modelSettings.model,
            mode: app.mode.key,
            intensity: ["strict", "balanced", "supportive"][app.intensity],
            think: app.modelSettings.effort,
            context: JSON.stringify(context),
            messages: tail.concat({role: "user", content: input}),
            files: snapshot.items,
            chatIndex: app.current,
            mcp: pane.mcpOn,
            vision: app.modelSettings.vision,
            nativeTools: app.modelSettings.nativeTools
        }
        // Shelf documents are user-attached chat material, not memory: send
        // them even when Course memory is off so deterministic reading works.
        const shelfExtra = ((app.chat && app.chat.extra) || {}).shelf || []
        if (shelfExtra.length) turn.shelf = shelfExtra
        const updates = {messages, retryTurn: null, draft: "", attachments: [], title: app.chat.title === "New chat" ? (input || files.items[0].name).slice(0,42) : app.chat.title}
        if (pictures.length) updates.activeImages = {index: messages.length, key: modelKey}
        messages.push({mine: true, body: question, caption, pictures})
        app.updateChat(updates)
        // a crash after this point loses at most the running answer
        if (app.chat.id) {
            localChat.saveMessages(app.chat.id, messages.length - 1, [messages[messages.length - 1]])
            app.touchChat(app.current)
        }
        editor.clear(); files.items = []
        startTurn(turn)
    }
    function startTurn(turn) {
        pendingTurn = turn
        liveThinking.expanded = false
        liveInvocations = []
        app.pendingChat = app.current
        app.lastError = ""
        app.partial = ""
        pane.partialQueue = ""
        thinkingText = ""
        beginFollow()
        localChat.send(turn)
    }
    function retry() {
        const turn = Object.assign({}, app.chat.retryTurn, {think: app.modelSettings.effort})
        app.updateChat({messages: app.chat.messages.slice(0, -1), retryTurn: null})
        startTurn(turn)
    }
    function send() {
        if (app.pendingChat !== -1) { app.toast("Wait for the current answer or stop it first."); return }
        const input = editor.text.trim()
        if (!input && !files.count) return
        const question = files.items.map(f => "[" + f.name + "]").concat(input || []).join("\n")
        const messages = (app.chat.messages || []).slice()
        if (app.live) {
            if (!app.modelSettings.ready) {
                if (app.modelSettings.error) app.dialog = "settings"
                else app.toast("Checking model availability…")
                return
            }
            modelTurn(input, question, messages)
            return
        }
    }
    component Paragraph: TextEdit {
        width: parent.width
        readOnly: true
        selectByMouse: true
        font.family: app.sans
        font.pixelSize: pane.width > 700 ? 17 : 16
        color: app.ink
        wrapMode: TextEdit.Wrap
        textFormat: TextEdit.PlainText
    }
    component Student: Rectangle {
        id: student
        objectName: "studentBubble"
        property string message
        property var pictures: []
        width: Math.min(parent.width * 0.88, Math.max(student.pictures.length ? 240 : 0, label.implicitWidth + 36))
        height: bubbleContent.height + 24
        anchors.right: parent.right
        radius: 17; bottomRightRadius: 5
        color: app.dark ? "#2B3731" : "#F0F2EE"
        Column {
            id: bubbleContent
            x: 18; y: 12; width: parent.width - 36
            spacing: 10
            Flow {
                width: parent.width
                spacing: 6
                visible: student.pictures.length > 0
                Repeater {
                    model: student.pictures
                    delegate: Rectangle {
                        required property var modelData
                        width: Math.min(220, chipRow.implicitWidth + 16)
                        height: 36; radius: 9
                        color: app.dark ? "#38443E" : "#E4E8E2"
                        Row {
                            id: chipRow
                            anchors { verticalCenter: parent.verticalCenter; left: parent.left; leftMargin: 5 }
                            spacing: 7
                            Image {
                                objectName: "sentImage"
                                width: 26; height: 26
                                anchors.verticalCenter: parent.verticalCenter
                                source: modelData.source
                                fillMode: Image.PreserveAspectCrop
                                sourceSize: Qt.size(52, 52)
                                smooth: true
                                cache: false
                                asynchronous: true
                                clip: true
                                Accessible.name: modelData.name
                            }
                            Txt {
                                text: modelData.name || "image"
                                size: 12
                                anchors.verticalCenter: parent.verticalCenter
                                width: Math.min(160, implicitWidth)
                                elide: Text.ElideMiddle
                            }
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: sentImagePopup.show(modelData)
                        }
                    }
                }
            }
            TextEdit {
                id: label
                objectName: "studentText"
                visible: !!student.message
                width: parent.width
                height: visible ? implicitHeight : 0
                readOnly: true
                selectByMouse: true
                font.family: app.sans
                font.pixelSize: 16
                color: app.ink
                text: student.message
                wrapMode: TextEdit.Wrap
                textFormat: TextEdit.PlainText
            }
        }
    }
    component TutorLabel: Row {
        spacing: 10
        Rectangle {
            width: 33; height: 33; radius: 11; color: app.green
            Mark { anchors.centerIn: parent; width: 23; tint: app.accentText }
        }
        Txt { height: 33; text: "Grove"; size: 16; weight: Font.DemiBold }
    }
    Popup {
        id: sentImagePopup
        objectName: "sentImagePopup"
        property var picture: ({})
        readonly property real maxWidth: Math.max(160, app.width - 90)
        readonly property real maxHeight: Math.max(120, app.height - 120)
        readonly property real aspect: enlargedImage.implicitWidth > 0 && enlargedImage.implicitHeight > 0 ? enlargedImage.implicitWidth / enlargedImage.implicitHeight : 1
        function show(picture) {
            sentImagePopup.picture = picture
            open()
        }
        parent: Overlay.overlay
        modal: true
        focus: true
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
        padding: 0
        width: enlargedImage.implicitWidth ? Math.min(maxWidth, enlargedImage.implicitWidth, maxHeight * aspect) : 10
        height: width / aspect
        x: Math.round((Overlay.overlay.width - width) / 2)
        y: Math.round((Overlay.overlay.height - height) / 2)
        background: Rectangle { color: "transparent" }
        Overlay.modal: Rectangle { color: "#B3000000" }
        contentItem: Item {
            Image {
                id: enlargedImage
                objectName: "enlargedSentImage"
                anchors.fill: parent
                readonly property bool imageReady: status === Image.Ready
                source: sentImagePopup.picture.source || ""
                fillMode: Image.PreserveAspectFit
                smooth: true
                cache: false
                asynchronous: true
                Accessible.name: sentImagePopup.picture.name || ""
            }
            Btn {
                objectName: "closeSentImage"
                anchors { top: parent.top; right: parent.right; margins: 8 }
                z: 2
                symbol: "x"; iconSize: 17; ink: "white"; fill: "#99000000"; over: "#CC000000"
                tip: "Close image"
                onClicked: sentImagePopup.close()
            }
        }
    }
    Flickable {
        id: thread
        objectName: "conversation"
        anchors { top: parent.top; bottom: courseStrip.visible ? courseStrip.top : composer.top; left: parent.left; right: parent.right; bottomMargin: 12 }
        clip: true; contentHeight: content.height + 24
        acceptedButtons: Qt.NoButton
        boundsBehavior: Flickable.StopAtBounds
        property bool autoFollow: false
        function followTo(goal) {
            if (!autoFollow) return
            goal = Math.max(0, goal)
            if (followAnim.running && Math.abs(followAnim.to - goal) < 1) return
            if (!followAnim.running && Math.abs(contentY - goal) < 1) return
            followAnim.to = goal
            followAnim.restart()
        }
        onContentHeightChanged: if (autoFollow) Qt.callLater(pane.updateFollow)
        WheelHandler {
            blocking: false
            onWheel: pane.userScrolled()
        }
        onDraggingChanged: if (dragging) pane.userScrolled()
        onFlickingChanged: if (flicking) pane.userScrolled()
        // wheel-driven scrolling never trips dragging/flicking, and child
        // wheel handling order is unreliable — but it always sets moving,
        // which programmatic follow animation never does
        onMovingChanged: if (moving) pane.userScrolled()
        ScrollBar.vertical: ScrollBar {
            width: 7
            onPressedChanged: if (pressed) pane.userScrolled()
        }
        Column {
            id: content
            topPadding: app.height > 910 ? 41 : app.height < 820 ? 15 : 24
            width: pane.columnWidth; anchors.horizontalCenter: parent.horizontalCenter
            spacing: app.height < 820 ? 15 : 24
            Repeater {
                id: messageRows
                model: app.chat.messages || []
                Column {
                    required property var modelData
                    required property int index
                    width: content.width; spacing: 11
                    Student { visible: modelData.mine; message: modelData.caption !== undefined ? modelData.caption : modelData.body; pictures: modelData.pictures || [] }
                    TutorLabel { visible: !modelData.mine }
                    InvocationList {
                        visible: pane.useInvocationList(modelData.invocations || [])
                        width: parent.width
                        entries: modelData.invocations || []
                        collapseCompleted: true
                    }
                    ThinkingPanel {
                        visible: (modelData.thinking || "").length > 0
                            && !pane.useInvocationList(modelData.invocations || [])
                        width: parent.width
                        content: modelData.thinking || ""
                        expanded: !!modelData.expanded
                    }
                    MathReply {
                        id: replyBody
                        visible: !modelData.mine && !!modelData.body.trim()
                        width: parent.width
                        sourceText: modelData.body
                        parts: modelData.parts || []
                        size: pane.width > 700 ? 16 : 15
                        showFooter: false
                        onCopyRequested: {
                            clipboard.text = sourceText
                            clipboard.selectAll(); clipboard.copy(); app.toast("Reply copied")
                        }
                    }
                    Repeater {
                        width: parent.width
                        model: !modelData.mine ? (modelData.replyImages || []) : []
                        delegate: Column {
                            required property var modelData
                            width: parent.width
                            spacing: 3
                            Rectangle {
                                width: replyPic.width + 2; height: replyPic.height + 2
                                radius: 10; color: app.inset; border.color: app.line
                                clip: true
                                Image {
                                    id: replyPic
                                    objectName: "replyImage"
                                    x: 1; y: 1
                                    readonly property real aspect: implicitWidth > 0 && implicitHeight > 0 ? implicitWidth / implicitHeight : 1.4
                                    readonly property real limit: Math.min(440, parent.parent.width - 2)
                                    width: implicitWidth ? Math.min(limit, Math.max(160, implicitWidth)) : 0
                                    height: width / aspect
                                    source: modelData.data ? "data:image/png;base64," + modelData.data : ""
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                    asynchronous: true
                                    Accessible.name: modelData.title || "picture"
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        hoverEnabled: true
                                        onClicked: sentImagePopup.show({source: replyPic.source, name: modelData.title || ""})
                                    }
                                    // stays hovered over the button too, so it does not flicker
                                    HoverHandler { id: picHover }
                                    Btn {
                                        id: picDownload
                                        objectName: "replyImageDownload"
                                        // hover-only on wide windows; thumbs are small at 760, so
                                        // the button stays visible there instead of hiding the picture
                                        visible: picHover.hovered || pane.width <= 760
                                        anchors { top: parent.top; right: parent.right; margins: 5 }
                                        width: 24; height: 24
                                        symbol: "download"; iconSize: 13; ink: app.ink
                                        fill: app.dark ? "#CC1B2430" : "#CCEDF1F8"
                                        tip: "Download"
                                        onClicked: {
                                            imageDownloader.imageData = modelData.data || ""
                                            imageDownloader.imageName = modelData.title || "picture"
                                            imageDownloader.open()
                                        }
                                    }
                                }
                            }
                            Row {
                                spacing: 6
                                Txt {
                                    text: modelData.title || ""
                                    size: 12; color: app.muted
                                    maximumLineCount: 1; elide: Text.ElideRight
                                    width: Math.min(implicitWidth, 300)
                                }
                                Txt {
                                    objectName: "replyImageSource"
                                    visible: /^https?:\/\//.test(modelData.source || "")
                                    text: "Source"
                                    size: 12; color: app.green
                                    font.underline: sourceLinkMouse.containsMouse
                                    MouseArea {
                                        id: sourceLinkMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: Qt.openUrlExternally(modelData.source)
                                    }
                                }
                                Txt {
                                    visible: !!(modelData.credit && (modelData.credit.author || modelData.credit.license))
                                    text: modelData.credit ? [modelData.credit.author, modelData.credit.license].filter(x => x).join(" · ") : ""
                                    size: 12; color: app.muted
                                    maximumLineCount: 1; elide: Text.ElideRight
                                    width: Math.min(implicitWidth, 260)
                                }
                            }
                        }
                    }
                    Paragraph { visible: !!modelData.error; text: modelData.error || ""; color: app.sine; textFormat: TextEdit.PlainText; font.pixelSize: 14 }
                    Column {
                        visible: !modelData.mine && (modelData.courseRecords || []).length > 0
                        width: parent.width; spacing: 3
                        property bool open: false
                        Btn {
                            objectName: "answerRecordsToggle"
                            symbol: parent.open ? "chevron-down" : "chevron-right"
                            iconSize: 12; size: 12; gap: 5; pad: 5; height: 24
                            fill: "transparent"; ink: app.muted
                            text: (modelData.courseRecords || []).length + " record(s) supplied to this answer"
                            onClicked: parent.open = !parent.open
                        }
                        Repeater {
                            model: parent.open ? (modelData.courseRecords || []) : []
                            Column {
                                required property var modelData
                                width: parent.width; spacing: 1
                                Txt {
                                    leftPadding: 12; textFormat: Text.PlainText
                                    text: modelData.title + " · " + modelData.id
                                    size: 12; color: app.green
                                }
                                Txt {
                                    leftPadding: 12; width: parent.width - 12
                                    wrapMode: Text.Wrap; textFormat: Text.PlainText
                                    text: modelData.text || "(empty)"
                                    size: 12; color: app.muted
                                }
                            }
                        }
                    }
                    Repeater {
                        width: parent.width
                        model: !modelData.mine ? (modelData.files || []) : []
                        delegate: FileCard {
                            required property var modelData
                            width: parent.width
                            fileName: modelData.name || ""
                            filePath: modelData.path || ""
                            filePages: modelData.pages
                            exists: typeof localChat === "undefined" ? true : localChat.fileExists(modelData.path || "")
                        }
                    }
                    Row {
                        visible: !modelData.mine && !!modelData.body.trim()
                        spacing: 8
                        Txt {
                            visible: !!modelData.usage && !!modelData.usage.model
                            text: (!!modelData.usage && !!modelData.usage.model) ? modelData.usage.model + " · "
                                + ((modelData.usage.elapsedMs ? modelData.usage.elapsedMs / 1000 : modelData.usage.total_duration / 1e9).toFixed(1) + " s")
                                + (modelData.usage.eval_count ? " · " + modelData.usage.eval_count + " tokens" : "") : ""
                            size: 12; color: app.muted
                            anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideRight
                        }
                        Item { width: 4 }
                        Btn {
                            objectName: "toggleLatex"
                            visible: replyBody.parts.length > 0
                            text: replyBody.raw ? "Show equations" : "Show LaTeX"
                            size: 12; height: 28; pad: 6; fill: "transparent"; ink: app.muted
                            onClicked: replyBody.raw = !replyBody.raw
                        }
                        Btn {
                            objectName: "copyReply"
                            symbol: "copy"; tip: "Copy reply"; ink: app.muted; height: 28; width: 28; iconSize: 15
                            onClicked: replyBody.copyRequested()
                        }
                    }
                    Btn {
                        objectName: "retryReply"
                        visible: app.live && !!app.chat.retryTurn && index === app.chat.messages.length - 1
                            && app.chat.retryTurn.model === app.modelSettings.model
                            && app.chat.retryTurn.provider.port === app.modelSettings.provider.port
                            && app.chat.retryTurn.provider.api === app.modelSettings.provider.api
                            && (app.chat.retryTurn.provider.cloud || "") === (app.modelSettings.provider.cloud || "")
                            && app.chat.retryTurn.provider.name === app.modelSettings.provider.name
                        enabled: app.pendingChat === -1 && app.modelSettings.ready
                        text: "Retry"; symbol: "refresh-cw"; iconSize: 15
                        ink: app.green; fill: app.mint; size: 13
                        onClicked: pane.retry()
                    }
                }
            }
            Column {
                width: parent.width; spacing: 11; visible: app.pendingChat === app.current && pane.summarySource < 0
                TutorLabel {}

                InvocationList {
                    visible: pane.useInvocationList(pane.liveInvocations)
                    width: parent.width
                    entries: pane.liveInvocations
                    collapseCompleted: true
                    reviewPending: !!pane.mcpReview.tool
                }
                FileDialog {
                    id: imageDownloader
                    property string imageData: ""
                    property string imageName: "picture"
                    title: "Download picture"
                    fileMode: FileDialog.SaveFile
                    defaultSuffix: "png"
                    nameFilters: ["PNG images (*.png)"]
                    currentFile: imageName.replace(/[^A-Za-z0-9 _.-]/g, "").trim() + ".png"
                    onAccepted: {
                        if (typeof localChat !== "undefined" && localChat.saveImageCopy(imageData, selectedFile))
                            app.toast("Downloaded")
                        else app.toast("Could not download the picture")
                    }
                }
                Rectangle {
                    objectName: "mcpReviewCard"
                    visible: app.pendingChat === app.current && !!pane.mcpReview.tool
                    width: parent.width; radius: 12
                    color: app.dark ? "#1B2A23" : "#EDF5EF"
                    border.color: app.dark ? "#2E4A3C" : "#CBE0D2"
                    height: reviewColumn.height + 22
                    Column {
                        id: reviewColumn
                        x: 11; y: 11; width: parent.width - 22; spacing: 7
                        Txt {
                            width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: (pane.mcpReview.title || (pane.mcpReview.tool || "").replace(/_/g, " ")) + " wants to run"
                            weight: Font.DemiBold; size: 13
                        }
                        Txt {
                            visible: !!pane.mcpReview.reason
                            width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: pane.mcpReview.reason || ""; size: 12; color: app.muted
                        }
                        Txt {
                            visible: !!pane.mcpReview.notesOpen
                            width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: "Your notes are open in this chat, so Grove asks each time."
                            size: 12; color: app.muted
                        }
                        Repeater {
                            model: pane.mcpReview.shortArguments || []
                            delegate: Txt {
                                required property var modelData
                                width: reviewColumn.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: modelData.name + ": " + modelData.text
                                size: 12; color: app.ink
                            }
                        }
                        // long string arguments (LaTeX source, pasted documents)
                        // are readable plain text in their own labelled boxes —
                        // never one escaped JSON line
                        Repeater {
                            model: pane.mcpReview.longArguments || []
                            delegate: Column {
                                required property var modelData
                                width: reviewColumn.width; spacing: 4
                                Txt {
                                    text: modelData.name; size: 12; color: app.muted
                                    textFormat: Text.PlainText
                                }
                                Rectangle {
                                    width: parent.width; radius: 8; color: app.inset; border.color: app.line
                                    height: Math.min(longArgText.implicitHeight + 16, 200)
                                    Flickable {
                                        anchors.fill: parent; anchors.margins: 8
                                        clip: true; contentHeight: longArgText.implicitHeight
                                        boundsBehavior: Flickable.StopAtBounds
                                        TextEdit {
                                            id: longArgText
                                            width: parent.width
                                            readOnly: true; selectByMouse: true
                                            wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                                            font.family: "monospace"; font.pixelSize: 12; color: app.ink
                                            text: modelData.text
                                        }
                                    }
                                }
                            }
                        }
                        Rectangle {
                            visible: (pane.mcpReview.arguments || "").replace(/\s/g, "") !== "{}"
                                     && !!(pane.mcpReview.arguments || "").trim()
                            width: parent.width; radius: 8; color: app.inset; border.color: app.line
                            height: Math.min(argsText.implicitHeight + 16, 130)
                            Flickable {
                                anchors.fill: parent; anchors.margins: 8
                                clip: true; contentHeight: argsText.implicitHeight
                                boundsBehavior: Flickable.StopAtBounds
                                TextEdit {
                                    id: argsText
                                    width: parent.width
                                    readOnly: true; selectByMouse: true
                                    wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                                    font.family: "monospace"; font.pixelSize: 12; color: app.ink
                                    text: pane.mcpReview.arguments || ""
                                }
                            }
                        }
                        Row {
                            spacing: 8
                            Btn {
                                objectName: "mcpAllowOnce"
                                text: "Allow once"; ink: app.accentText; fill: app.green
                                onClicked: localChat.decideMcp("once")
                            }
                            Btn {
                                objectName: "mcpAlwaysAllow"
                                text: "Always allow"; ink: app.green
                                tip: "Allow this tool without asking in future turns. You can reset this from the Tools menu."
                                onClicked: localChat.decideMcp("always")
                            }
                            Btn {
                                objectName: "mcpSkip"
                                text: "Skip"; ink: app.muted
                                onClicked: localChat.decideMcp("skip")
                            }
                        }
                    }
                }
                ThinkingPanel {
                    id: liveThinking
                    visible: pane.thinkingText.length > 0 && !pane.useInvocationList(pane.liveInvocations)
                    width: parent.width
                    content: pane.thinkingText
                    streaming: !app.partial.trim()
                }
                Paragraph {
                    visible: !app.partial.trim() && !pane.thinkingText && !pane.mcpReview.tool
                    text: "Generating…"; textFormat: TextEdit.PlainText
                    color: app.muted
                }
                MathReply {
                    // streaming uses the same renderer as the finished answer so
                    // the text does not visibly re-lay-out at completion
                    visible: !!app.partial.trim()
                    width: parent.width
                    sourceText: app.partial
                    parts: []
                    size: pane.width > 700 ? 16 : 15
                }
                Repeater {
                    width: parent.width
                    model: pane.liveFiles
                    delegate: FileCard {
                        required property var modelData
                        fileName: modelData.name || ""
                        filePath: modelData.path || ""
                        filePages: modelData.pages
                        exists: modelData.exists !== false
                    }
                }
            }
        }
        TextEdit { id: clipboard; visible: false }
    }
    Column {
        visible: !app.chat.question && !(app.chat.messages || []).length
        anchors.centerIn: thread; spacing: 18
        Mark { width: 55; anchors.horizontalCenter: parent.horizontalCenter }
        Txt {
            anchors.horizontalCenter: parent.horizontalCenter
            horizontalAlignment: Text.AlignHCenter
            text: app.mode.welcome; size: 30; font.family: app.serif
        }
    }
    JumpToEnd {
        objectName: "chatJumpEnd"
        viewport: thread
        anchors { right: thread.right; bottom: thread.bottom; rightMargin: 14; bottomMargin: 6 }
        onJumping: pane.userScrolled()
    }
    // ---- course memory strip: active records, misses, lesson, capture review ----
    Rectangle {
        id: courseStrip
        objectName: "courseStrip"
        visible: pane.courseEnabled() && !!(
            (pane.courseInfo.records || []).length || (pane.courseInfo.misses || []).length
            || pane.courseInfo.capture || pane.courseInfo.suggestion || pane.courseInfo.routeError
            || (pane.courseInfo.lesson || []).length)
        anchors { horizontalCenter: parent.horizontalCenter; bottom: composer.top; bottomMargin: 6 }
        width: pane.columnWidth
        height: visible ? Math.min(220, courseColumn.implicitHeight + 14 + (captureActions.visible ? captureActions.height + 13 : 0)) : 0
        color: app.inset; radius: 12; border.color: app.edge
        clip: true
        Flickable {
        clip: true
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
        height: parent.height - (captureActions.visible ? captureActions.height + 13 : 0)
        contentHeight: courseColumn.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        Column {
            id: courseColumn
            x: 10; y: 7; width: parent.width - 20; spacing: 6
            Row {
                visible: !pane.courseInfo.capture
                spacing: 7; width: parent.width
                Btn {
                    objectName: "coursePanelToggle"
                    symbol: pane.courseOpen ? "chevron-down" : "chevron-right"
                    iconSize: 12; size: 12; gap: 5; pad: 6; height: 24
                    fill: "transparent"; ink: app.muted
                    text: {
                        const info = pane.courseInfo
                        const records = (info.records || []).length
                        const misses = (info.misses || []).length
                        let label = "Course memory · "
                        if (info.routing) label += "searching…"
                        else if (info.routeError) label += "lookup failed"
                        else label += records ? records + " record" + (records === 1 ? "" : "s") : "no records"
                        if (misses) label += " · " + misses + " missing"
                        return label
                    }
                    onClicked: pane.courseOpen = !pane.courseOpen
                }
            }
            // ---- formula/rule suggestion: visible even with the strip collapsed ----
            Column {
                objectName: "suggestionCard"
                visible: !!pane.courseInfo.suggestion
                width: parent.width; spacing: 5
                Txt {
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: "Remember this formula or rule?"
                    size: 12; weight: Font.DemiBold
                }
                Txt {
                    objectName: "suggestionText"
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: "\u201C" + (pane.courseInfo.suggestion || "") + "\u201D"
                    size: 12; color: app.muted
                }
                Row {
                    spacing: 8
                    Btn {
                        objectName: "suggestionAccept"
                        text: "Plan save"; size: 12; ink: app.accentText; fill: app.green; over: app.pressedGreen
                        implicitHeight: 26
                        tip: "Plan capturing this verbatim into course memory. Nothing is saved before you review and Apply"
                        onClicked: {
                            localChat.decideSuggestion(app.current, app.modelSettings.provider, app.modelSettings.model, true)
                            pane.courseOpen = true
                            pane.refreshCourse()
                        }
                    }
                    Btn {
                        objectName: "suggestionDecline"
                        text: "Not now"; size: 12; ink: app.muted
                        implicitHeight: 26
                        onClicked: {
                            localChat.decideSuggestion(app.current, app.modelSettings.provider, app.modelSettings.model, false)
                            pane.refreshCourse()
                        }
                    }
                }
            }
            Column {
                visible: pane.courseOpen
                width: parent.width; spacing: 6
                Txt {
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    visible: !!pane.courseInfo.selectionNote && !pane.courseInfo.routing
                    text: pane.courseInfo.selectionNote || ""
                    size: 12; color: app.muted
                }
                Repeater {
                    model: pane.courseOpen ? (pane.courseInfo.records || []) : []
                    Column {
                        required property var modelData
                        width: parent.width; spacing: 2
                        property bool expand: false
                        Row {
                            spacing: 6
                            Btn {
                                objectName: "courseRecordToggle"
                                symbol: "book-open"; iconSize: 12; size: 12; gap: 5; pad: 4; height: 22
                                fill: "transparent"; ink: app.green
                                text: modelData.title
                                onClicked: parent.parent.expand = !parent.parent.expand
                            }
                        }
                        Txt {
                            visible: parent.expand
                            width: parent.width - 12; leftPadding: 12
                            wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: modelData.text || "(empty)"
                            size: 12; color: app.muted
                        }
                    }
                }
                Txt {
                    visible: !!pane.courseInfo.routeError
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: "Course lookup failed: " + (pane.courseInfo.routeError || "")
                    size: 12; color: app.sine
                }
                Repeater {
                    model: pane.courseOpen ? (pane.courseInfo.misses || []) : []
                    Txt {
                        required property string modelData
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: "Missing rule: " + modelData + ". Supply it and the tutor can propose saving it"
                        size: 12; color: app.sine
                    }
                }
                Column {
                    visible: (pane.courseInfo.lesson || []).length > 0
                    width: parent.width; spacing: 3
                    Repeater {
                        model: pane.courseInfo.lesson || []
                        Row {
                            required property string modelData
                            required property int index
                            spacing: 6
                            Glyph {
                                size: 12; anchors.verticalCenter: parent.verticalCenter
                                name: index + 1 < (pane.courseInfo.step || 1) ? "check" : index + 1 === (pane.courseInfo.step || 1) ? "arrow-right" : "ellipsis"
                                tint: index + 1 === (pane.courseInfo.step || 1) ? app.green : app.muted
                            }
                            Txt {
                                anchors.verticalCenter: parent.verticalCenter
                                text: modelData; size: 12; textFormat: Text.PlainText
                                color: index + 1 === (pane.courseInfo.step || 1) ? app.ink : app.muted
                            }
                        }
                    }
                }
            }
                // ---- memory-agent review: visible even with the strip collapsed ----
                Column {
                    id: captureCard
                    objectName: "captureCard"
                    visible: !!pane.courseInfo.capture
                    width: parent.width; spacing: 5
                    property var capture: pane.courseInfo.capture
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: "Save to memory?"
                        size: 12; weight: Font.DemiBold
                    }
                    Txt {
                        objectName: "captureRequest"
                        visible: !!(parent.capture && parent.capture.kind === "request" && parent.capture.request)
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: parent.capture ? "Tutor asked: " + (parent.capture.request || "") : ""
                        size: 12; color: app.muted
                    }
                    Repeater {
                        model: parent.capture ? (parent.capture.proposal || []) : []
                        Column {
                            required property var modelData
                            width: parent.width; spacing: 2
                            // every row expands by default: the learner must see the
                            // full text being saved — creates included — before Apply
                            property bool expand: true
                            Row {
                                spacing: 6
                                Btn {
                                    symbol: "pencil"; iconSize: 11; size: 12; gap: 5; pad: 4; height: 22
                                    fill: "transparent"; ink: app.green
                                    text: modelData.label || ((modelData.action || "") + " · " + (modelData.title || modelData.scope || ""))
                                    onClicked: parent.parent.expand = !parent.parent.expand
                                }
                            }
                            Txt {
                                visible: parent.expand && !!(modelData.before && modelData.before !== "(empty)")
                                width: parent.width - 12; leftPadding: 12
                                wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: "Before: " + (modelData.before || "")
                                size: 12; color: app.sine
                            }
                            Txt {
                                visible: parent.expand
                                width: parent.width - 12; leftPadding: 12
                                wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: (modelData.before && modelData.before !== "(empty)" ? "After: " : "")
                                    + (modelData.after || modelData.text || "")
                                size: 12; color: app.muted
                            }
                        }
                    }
                    Txt {
                        visible: !!(parent.capture && parent.capture.error)
                        width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        text: parent.capture ? (parent.capture.error || "") : ""
                        size: 12; color: app.sine
                    }
                    InvocationList {
                        width: parent.width
                        entries: parent.capture ? (parent.capture.invocations || []) : []
                    }
                    Row {
                        spacing: 8
                        visible: !!(captureCard.capture && !(captureCard.capture.proposal || []).length
                                    && ["failed", "timeout"].indexOf(captureCard.capture.status || "") !== -1)
                        Btn {
                            objectName: "captureRetry"
                            visible: !!(captureCard.capture && captureCard.capture.retryable)
                            text: "Retry"; size: 12; ink: app.accentText; fill: app.green; over: app.pressedGreen
                            implicitHeight: 26
                            tip: "Continue the same memory request without discarding validated work"
                            onClicked: { localChat.retryCapture(app.current, app.modelSettings.provider, app.modelSettings.model); pane.refreshCourse() }
                        }
                        Btn {
                            objectName: "captureDismiss"
                            text: "Dismiss"; size: 12; ink: app.sine
                            implicitHeight: 26
                            onClicked: { localChat.dismissCapture(app.current); pane.refreshCourse() }
                        }
                    }
                }
        }
        }
        // ---- Apply/Discard are pinned OUTSIDE the scroll area: always fully
        // visible while a proposal waits, never clipped by the 220px cap ----
        Row {
            id: captureActions
            anchors { left: parent.left; leftMargin: 10; bottom: parent.bottom; bottomMargin: 7 }
            spacing: 8
            visible: !!(pane.courseInfo.capture && (pane.courseInfo.capture.proposal || []).length > 0)
            height: visible ? 26 : 0
            Btn {
                objectName: "captureApply"
                text: "Apply"; size: 12; ink: app.accentText; fill: app.green; over: app.pressedGreen
                implicitHeight: 26
                onClicked: { localChat.approveCapture(app.current); pane.refreshCourse() }
            }
            Btn {
                objectName: "captureDiscard"
                text: "Discard"; size: 12; ink: app.sine
                implicitHeight: 26
                onClicked: { localChat.discardCapture(app.current); pane.refreshCourse() }
            }
        }
    }

    Rectangle {
        anchors.fill: composer; anchors.topMargin: 3; anchors.bottomMargin: -3
        visible: composer.visible
        color: "#080E3927"; radius: composer.radius
    }
    Txt {
        visible: !app.live
        anchors { horizontalCenter: parent.horizontalCenter; bottom: footer.top; bottomMargin: 18 }
        text: "No model connected"
        size: 14; color: app.muted
    }
    Rectangle {
        id: composer
        visible: app.live
        anchors { horizontalCenter: parent.horizontalCenter; bottom: footer.top }
        width: pane.columnWidth; height: composeColumn.implicitHeight + 25
        color: app.surface
        radius: 18; border.color: editor.activeFocus ? "#78A392" : app.edge
        Column {
            id: composeColumn
            x: 13; y: 12; width: parent.width - 26; spacing: 9
            Row {
                id: activeRow
                spacing: 8
                readonly property var active: app.chat && app.chat.activeImages ? app.chat.activeImages : null
                readonly property var source: active && app.chat.messages && active.index >= 0 && active.index < app.chat.messages.length
                    ? app.chat.messages[active.index] : null
                readonly property int count: source && source.pictures ? source.pictures.length : 0
                readonly property bool paused: !!active && active.key !== app.modelSettings.key
                visible: count > 0
                height: visible ? 26 : 0
                Glyph { name: "image"; size: 14; tint: app.muted; anchors.verticalCenter: parent.verticalCenter }
                Txt {
                    anchors.verticalCenter: parent.verticalCenter
                    size: 12; color: app.muted; textFormat: Text.PlainText
                    text: activeRow.paused
                        ? activeRow.count + " saved image(s) · paused, reattach for this model"
                        : activeRow.count + " active image(s) · resent with follow-ups"
                }
                Btn {
                    objectName: "clearActiveImages"
                    text: "Remove"; size: 12; ink: app.sine; implicitHeight: 24
                    anchors.verticalCenter: parent.verticalCenter
                    onClicked: app.updateChat({activeImages: null})
                }
            }
            Attachments { id: files; width: parent.width }
            ScrollView {
                width: parent.width; height: Math.max(39,Math.min(125, editor.contentHeight + 10))
                clip: true
                TextArea {
                    id: editor
                    objectName: "composer"
                    font.family: app.sans; font.pixelSize: 16
                    wrapMode: TextEdit.Wrap
                    color: app.ink; placeholderTextColor: app.muted
                    placeholderText: app.mode.key === "teach" && app.chat.question ? "Ask a follow-up question…" : app.mode.placeholder
                    leftPadding: 6; topPadding: 5; background: null
                    ContextMenu.menu: Menu {
                        MenuItem { text: "Undo"; enabled: editor.canUndo; onTriggered: editor.undo() }
                        MenuItem { text: "Redo"; enabled: editor.canRedo; onTriggered: editor.redo() }
                        MenuSeparator {}
                        MenuItem { text: "Cut"; enabled: !!editor.selectedText; onTriggered: editor.cut() }
                        MenuItem { text: "Copy"; enabled: !!editor.selectedText; onTriggered: editor.copy() }
                        MenuItem {
                            text: "Paste"
                            onTriggered: {
                                if (!files.pasteImages()) editor.paste()
                                editor.forceActiveFocus()
                            }
                        }
                        MenuItem {
                            text: "Delete"; enabled: !!editor.selectedText
                            onTriggered: editor.remove(editor.selectionStart, editor.selectionEnd)
                        }
                        MenuSeparator {}
                        MenuItem { text: "Select All"; enabled: editor.length > 0; onTriggered: editor.selectAll() }
                    }
                    Keys.onPressed: event => {
                        if (event.matches(StandardKey.Paste)) {
                            event.accepted = files.pasteImages()
                        } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !(event.modifiers & Qt.ShiftModifier)) {
                            event.accepted = true; pane.send()
                        }
                    }
                }
            }
            RowLayout {
                id: composerControls
                width: parent.width; spacing: 10
                readonly property real fixedWidth: attachButton.implicitWidth + composerSeparator.implicitWidth + sendButton.implicitWidth
                    + (courseToggle.visible ? courseToggle.implicitWidth + 10 : 0)
                    + (mcpToggle.visible ? mcpToggle.implicitWidth + 10 : 0)
                readonly property real intensityReserve: fixedWidth + 10 * (5 + (thinking.visible ? 1 : 0))
                    + (thinking.visible ? thinking.implicitWidth : 0) + intensityButton.implicitWidth
                readonly property bool showIntensity: !!app.mode.intensity && composeColumn.width - intensityReserve >= 110
                readonly property real modeAvailable: composeColumn.width - fixedWidth
                    - 10 * (4 + (thinking.visible ? 1 : 0) + (intensityButton.visible ? 1 : 0))
                    - (thinking.visible ? thinking.implicitWidth : 0)
                    - (intensityButton.visible ? intensityButton.implicitWidth : 0)
                Btn {
                    id: attachButton
                    objectName: "attachFiles"
                    symbol: "paperclip"; iconSize: 19; tip: "Attach files or paste images with Ctrl+V"; ink: app.muted
                    onClicked: files.pick()
                }
                Rectangle { id: composerSeparator; implicitWidth: 1; implicitHeight: 19; color: app.line }
                ModeSwitch {
                    available: composerControls.modeAvailable
                }
                Btn {
                    id: thinking
                    objectName: "thinkingPicker"
                    readonly property var settings: app.modelSettings
                    visible: app.live && (settings.namedEffort || settings.options.length > 1)
                    enabled: app.pendingChat === -1
                    symbol: "brain"; iconSize: 17; gap: 6; size: 13; pad: 8
                    trailing: "chevron-down"
                    ink: settings.effort ? app.green : app.muted
                    text: (composeColumn.width < 435 ? "" : settings.namedEffort ? "Effort: " : "Thinking: ") + settings.label(settings.effort)
                    tip: "Thinking options for " + settings.model
                    onClicked: effortMenu.open()
                    Popup {
                        id: effortMenu
                        padding: 5; y: -height - 5; margins: 8
                        background: Rectangle { radius: 12; color: app.surface; border.color: app.edge }
                        contentItem: Column {
                            Repeater {
                                model: thinking.settings.namedEffort ? [null].concat(thinking.settings.options) : thinking.settings.options
                                Btn {
                                    required property var modelData
                                    width: 150; start: true
                                    text: thinking.settings.label(modelData)
                                    trailing: thinking.settings.effort === modelData ? "check" : ""
                                    onClicked: {
                                        thinking.settings.setEffort(modelData)
                                        effortMenu.close()
                                    }
                                }
                            }
                        }
                    }
                }
                Btn {
                    id: intensityButton
                    objectName: "hintIntensity"
                    visible: composerControls.showIntensity
                    text: ["Strict","Balanced","Supportive"][app.intensity]; size: 12; ink: app.muted
                    trailing: "sliders-horizontal"; tip: "Change hint intensity"
                    onClicked: app.intensity = (app.intensity+1)%3
                }
                Btn {
                    id: mcpToggle
                    objectName: "mcpToggle"
                    visible: app.live
                    symbol: "globe"; iconSize: 16; gap: 6; size: 12; pad: 7
                    ink: pane.mcpOn ? app.green : app.muted
                    text: composeColumn.width < 720 ? "" : "Tools"
                    tip: (composeColumn.width < 720 ? "Tools, " + (pane.mcpOn ? "on" : "off") + ". " : "")
                         + "Online search, PDFs and other connected tools"
                    onClicked: {
                        if (!localChat.mcpAvailable() && !app.modelSettings.toolSupport) { app.dialog = "tools"; return }
                        mcpMenu.open()
                    }
                    Popup {
                        id: mcpMenu
                        padding: 5; y: -height - 5; margins: 8
                        background: Rectangle { radius: 12; color: app.surface; border.color: app.edge }
                        contentItem: Column {
                            Btn {
                                objectName: "mcpToggleOn"
                                width: 230; start: true
                                text: "External tools"
                                trailing: pane.mcpOn ? "check" : ""
                                onClicked: {
                                    pane.mcpOn = !pane.mcpOn
                                    localChat.setMcpEnabled(pane.mcpOn)
                                    mcpMenu.close()
                                }
                            }
                            Btn {
                                objectName: "mcpNativeTools"
                                width: 230; start: true
                                visible: app.modelSettings.toolSupport
                                text: "Native tool calls"
                                trailing: app.modelSettings.nativeTools ? "check" : ""
                                tip: "Use the provider's tool-calling interface instead of textual JSON calls"
                                onClicked: {
                                    app.modelSettings.setNativeTools(!app.modelSettings.nativeTools)
                                    mcpMenu.close()
                                }
                            }
                            Btn {
                                objectName: "mcpManageTools"
                                width: 230; start: true
                                text: "Manage tools"
                                onClicked: { app.dialog = "tools"; mcpMenu.close() }
                            }
                            Btn {
                                objectName: "mcpResetAlways"
                                width: 230; start: true
                                text: "Ask again for every tool"
                                tip: "Forget every always-allow decision; each tool asks again"
                                onClicked: { localChat.resetMcpAlways(); mcpMenu.close() }
                            }
                        }
                    }
                }
                Btn {
                    id: courseToggle
                    objectName: "courseToggle"
                    visible: app.live && !!localChat && !!localChat.courseMemory
                    symbol: "book-marked"; iconSize: 16; gap: 6; size: 12; pad: 7
                    ink: pane.courseEnabled() ? app.green : app.muted
                    text: composeColumn.width < 720 ? "" : "Course memory"
                    tip: (composeColumn.width < 720 ? "Course memory, " + (pane.courseEnabled() ? "on" : "off") + ". " : "")
                        + "Look up your notes before answering"
                    onClicked: pane.toggleCourse()
                }
                Item { Layout.fillWidth: true }
                Btn {
                    id: sendButton
                    objectName: "sendButton"
                    readonly property bool generating: app.pendingChat === app.current && pane.summarySource < 0
                    symbol: generating ? "x" : "arrow-up"; iconSize: 21; tip: generating ? "Stop generating" : "Send   Enter"; implicitWidth: 38; implicitHeight: 38; curve: 12
                    fill: app.green; over: app.pressedGreen; ink: app.accentText
                    onClicked: {
                        if (generating) localChat.stop()
                        else if (!editor.text.trim() && !files.count) editor.forceActiveFocus()
                        else pane.send()
                    }
                }
            }
        }
    }
    readonly property int successfulPairs: {
        const msgs = app.chat.messages || []
        let count = 0
        for (let j = 1; j < msgs.length; j += 2)
            if (msgs[j].usage && !msgs[j].error) count++
        return count
    }
    DropArea {
        objectName: "bookDrop"
        anchors.fill: parent
        keys: ["text/uri-list"]
        onEntered: drag => {
            drag.accepted = drag.hasUrls && drag.urls.some(u => /\.(pdf|txt|md)$/i.test(u.toString()))
        }
        onDropped: drop => {
            const docs = drop.urls.filter(u => /\.(pdf|txt|md)$/i.test(u.toString()))
            if (docs.length) {
                pane.addToShelf(docs[0].toString())
                drop.accepted = true
            }
        }
    }
    Connections {
        target: typeof localChat !== "undefined" ? localChat : null
        // single source of truth: adding the first server in the Tools screen
        // switches tools on mid-chat without a restart
        function onMcpToolsChanged() { pane.mcpOn = localChat.mcpEnabled() }
        function onNotice(text) { app.toast(text) }
    }
    function openPdfFor(url) {
        pane.addToShelf(url)
    }
    Component.onCompleted: {
        files.pdfHandler = url => pane.addToShelf(url)
        // the tools on/off choice persists across chats and restarts
        if (typeof localChat !== "undefined") pane.mcpOn = localChat.mcpEnabled()
    }
    Item {
        id: footer
        width: parent.width; height: app.height > 800 ? 47 : 36
        anchors.bottom: parent.bottom
        Row {
            anchors.centerIn: parent; spacing: 6
            Glyph { name: "lock-keyhole"; size: 12; tint: app.muted; anchors.verticalCenter: parent.verticalCenter }
            Txt {
                text: !app.live ? "No model connected"
                      : app.modelSettings.ready ? (app.localOnly
                          ? "On this computer"
                          : "Cloud · " + app.modelSettings.provider.name + " · "
                            + (pane.courseEnabled() ? "Chats and course notes are sent" : "Chats are sent"))
                      : app.modelSettings.error ? "Model unavailable · Open model settings"
                      : app.localOnly ? "Checking local model…" : "Checking cloud model…"
                color: app.muted; size: 12; textFormat: Text.PlainText
            }
            Btn {
                objectName: "contextCue"
                visible: pane.successfulPairs > 6
                anchors.verticalCenter: parent.verticalCenter
                text: "Latest 6 exchanges · Manage"; symbol: "scan-text"; size: 11; iconSize: 12; gap: 5; pad: 6
                ink: app.muted; fill: "transparent"; over: app.hover
                tip: "New turns only include the latest six exchanges. Summary uses the opening and up to 11 recent exchanges; details may be omitted."
                onClicked: app.manageChat(app.current)
            }
        }
    }
}
