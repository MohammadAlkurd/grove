import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The message box under the chat: attachments, the editor and its controls.
Rectangle {
    id: composer
    required property Conversation conversation
    readonly property alias editor: editBox
    readonly property alias files: attached
    visible: app.live
    width: conversation.columnWidth; height: composeColumn.implicitHeight + 25
    color: app.surface
    radius: 18; border.color: editBox.activeFocus ? "#78A392" : app.edge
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
        Attachments { id: attached; width: parent.width }
        ScrollView {
            width: parent.width; height: Math.max(39,Math.min(125, editBox.contentHeight + 10))
            clip: true
            TextArea {
                id: editBox
                objectName: "composer"
                font.family: app.sans; font.pixelSize: 16
                wrapMode: TextEdit.Wrap
                color: app.ink; placeholderTextColor: app.muted
                placeholderText: app.mode.key === "teach" && app.chat.question ? "Ask a follow-up question…" : app.mode.placeholder
                leftPadding: 6; topPadding: 5; background: null
                ContextMenu.menu: Menu {
                    MenuItem { text: "Undo"; enabled: editBox.canUndo; onTriggered: editBox.undo() }
                    MenuItem { text: "Redo"; enabled: editBox.canRedo; onTriggered: editBox.redo() }
                    MenuSeparator {}
                    MenuItem { text: "Cut"; enabled: !!editBox.selectedText; onTriggered: editBox.cut() }
                    MenuItem { text: "Copy"; enabled: !!editBox.selectedText; onTriggered: editBox.copy() }
                    MenuItem {
                        text: "Paste"
                        onTriggered: {
                            if (!attached.pasteImages()) editBox.paste()
                            editBox.forceActiveFocus()
                        }
                    }
                    MenuItem {
                        text: "Delete"; enabled: !!editBox.selectedText
                        onTriggered: editBox.remove(editBox.selectionStart, editBox.selectionEnd)
                    }
                    MenuSeparator {}
                    MenuItem { text: "Select All"; enabled: editBox.length > 0; onTriggered: editBox.selectAll() }
                }
                Keys.onPressed: event => {
                    if (event.matches(StandardKey.Paste)) {
                        event.accepted = attached.pasteImages()
                    } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && !(event.modifiers & Qt.ShiftModifier)) {
                        event.accepted = true; conversation.send()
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
                onClicked: attached.pick()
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
                ink: conversation.mcpOn ? app.green : app.muted
                text: composeColumn.width < 720 ? "" : "Tools"
                tip: (composeColumn.width < 720 ? "Tools, " + (conversation.mcpOn ? "on" : "off") + ". " : "")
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
                            trailing: conversation.mcpOn ? "check" : ""
                            onClicked: {
                                conversation.mcpOn = !conversation.mcpOn
                                localChat.setMcpEnabled(conversation.mcpOn)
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
                ink: conversation.courseEnabled() ? app.green : app.muted
                text: composeColumn.width < 720 ? "" : "Course memory"
                tip: (composeColumn.width < 720 ? "Course memory, " + (conversation.courseEnabled() ? "on" : "off") + ". " : "")
                    + "Look up your notes before answering"
                onClicked: conversation.toggleCourse()
            }
            Item { Layout.fillWidth: true }
            Btn {
                id: sendButton
                objectName: "sendButton"
                readonly property bool generating: app.pendingChat === app.current && conversation.summarySource < 0
                symbol: generating ? "x" : "arrow-up"; iconSize: 21; tip: generating ? "Stop generating" : "Send   Enter"; implicitWidth: 38; implicitHeight: 38; curve: 12
                fill: app.green; over: app.pressedGreen; ink: app.accentText
                onClicked: {
                    if (generating) localChat.stop()
                    else if (!editBox.text.trim() && !attached.count) editBox.forceActiveFocus()
                    else conversation.send()
                }
            }
        }
    }
}
