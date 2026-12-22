import QtQuick
import QtQuick.Controls.Basic

Column {
    id: pins
    readonly property var store: app.modelSettings
    readonly property var scopes: [
        { key: "all", label: "All modes" },
        { key: "normal", label: "Normal" },
        { key: "teach", label: "Teach" },
        { key: "guide", label: "Guide" }
    ]
    property int scopeIndex: 0
    readonly property string scope: scopes[scopeIndex].key
    property string loadedNote: ""
    property string proposal: ""
    property string proposalBase: ""
    property bool reviewing: false
    property bool proposing: false
    property string feedback: ""
    property string proposalModel: ""
    readonly property bool dirty: editor.text !== loadedNote
    readonly property var memoryProvider: store.providers[store.memory.index] || ({})
    spacing: 10

    function load() {
        if (typeof localChat === "undefined") return
        loadedNote = localChat.pinnedNote(scope)
        editor.text = loadedNote
        proposal = ""
        proposalBase = ""
        reviewing = false
        feedback = ""
    }
    function cancelProposal() {
        if (proposing && typeof localChat !== "undefined") localChat.cancelPin()
        proposing = false
    }
    onScopeChanged: {
        cancelProposal()
        load()
    }
    Component.onCompleted: load()
    Component.onDestruction: cancelProposal()
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onPinProposal(text, error) {
            pins.proposing = false
            if (error) {
                pins.feedback = error
                return
            }
            pins.proposal = text
            pins.proposalBase = pins.loadedNote
            pins.reviewing = true
            pins.feedback = ""
        }
    }
    component Note: Txt {
        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 13
        lineHeight: 1.2; textFormat: Text.PlainText
    }
    component Input: TextField {
        width: parent.width; height: 40; leftPadding: 12
        font.family: app.sans; font.pixelSize: 14; color: app.ink
        placeholderTextColor: app.muted
        background: Rectangle { color: app.inset; border.color: parent.activeFocus ? app.green : app.line; radius: 9 }
    }

    Txt { text: "Pinned memory"; weight: Font.DemiBold; size: 15 }
    Note {
        text: "One short note per scope. The note is sent with every matching chat turn, including to cloud providers when one is selected."
        color: app.sine
    }
    Row {
        spacing: 5
        Repeater {
            model: pins.scopes
            Btn {
                required property int index
                required property var modelData
                objectName: "scope-" + modelData.key
                text: modelData.label; size: 13
                fill: pins.scopeIndex === index ? app.mint : "transparent"
                ink: pins.scopeIndex === index ? app.green : app.ink
                enabled: !pins.dirty && !pins.proposing && !pins.reviewing
                onClicked: pins.scopeIndex = index
            }
        }
    }
    Rectangle {
        width: parent.width; height: noteArea.implicitHeight + 16; radius: 9
        color: app.inset; border.color: noteArea.activeFocus ? app.green : app.line
        TextArea {
            id: noteArea
            objectName: "pinEditor"
            x: 8; y: 8; width: parent.width - 16
            font.family: app.sans; font.pixelSize: 14; color: app.ink
            wrapMode: TextEdit.Wrap; selectByMouse: true
            readOnly: pins.proposing || pins.reviewing
            placeholderText: "Example: prefer metric units and concise answers"
            placeholderTextColor: app.muted
            background: null
        }
    }
    // editor alias used by logic above
    readonly property alias editor: noteArea
    Row {
        spacing: 8
        Btn {
            objectName: "savePin"
            text: "Save"; fill: app.green; ink: app.accentText; over: app.pressedGreen
            enabled: pins.dirty && typeof localChat !== "undefined"
            onClicked: {
                const error = localChat.savePin(pins.scope, pins.loadedNote, noteArea.text)
                if (error) pins.feedback = error
                else {
                    pins.feedback = ""
                    pins.load()
                    app.toast(noteArea.text.trim() ? "Pinned note saved" : "Pinned note cleared")
                }
            }
        }
        Btn {
            objectName: "discardPinEdit"
            visible: pins.dirty && !pins.proposing && !pins.reviewing
            text: "Discard"; ink: app.sine
            onClicked: pins.load()
        }
        Txt {
            visible: pins.dirty; height: 30
            text: "Unsaved changes"; color: app.sine; size: 13
        }
    }
    Rectangle { width: parent.width; height: 1; color: app.line }
    Txt { text: "Ask the memory agent"; weight: Font.DemiBold; size: 15 }
    Note {
        text: "The selected note and your request are sent to " + (pins.memoryProvider.name || "the selected provider")
            + " · " + store.memory.model + ". Nothing is saved without your approval."
    }
    Input {
        id: pinRequest
        objectName: "pinRequest"
        placeholderText: "Ask for a change…"
        enabled: !pins.proposing
    }
    Row {
        spacing: 8
        Btn {
            objectName: "proposePin"
            text: pins.proposing ? "Proposing…" : "Propose edit"
            symbol: "sparkles"; ink: app.green; fill: app.mint
            enabled: !pins.proposing && !pins.reviewing && !pins.dirty && pinRequest.text.trim().length > 0
                && typeof localChat !== "undefined" && (store.prefs.shared ? store.ready : !!store.memory.model)
            onClicked: {
                pins.feedback = ""
                pins.proposing = true
                pins.proposalModel = store.memory.model
                localChat.proposePin(pins.memoryProvider, store.memory.model, pins.scope, pinRequest.text.trim())
            }
        }
        Btn {
            visible: pins.proposing
            text: "Cancel"; ink: app.sine
            onClicked: pins.cancelProposal()
        }
    }
    Note {
        visible: !!pins.feedback
        text: pins.feedback; color: app.sine
    }
    Note {
        visible: !store.prefs.shared && !store.memory.model
        text: "Using chat model until a memory model is selected."
    }
    Column {
        visible: pins.reviewing
        width: parent.width; spacing: 8
        Txt {
            text: pins.proposal === "" ? "Proposed change: remove the note entirely" : "Proposed replacement"
            weight: Font.DemiBold; size: 14
        }
        Rectangle {
            visible: pins.proposal !== ""
            width: parent.width; height: proposalView.implicitHeight + 16; radius: 9
            color: app.inset; border.color: app.line
            TextEdit {
                id: proposalView
                objectName: "pinProposalView"
                x: 8; y: 8; width: parent.width - 16
                text: pins.proposal
                readOnly: true; selectByMouse: true
                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                font.family: app.sans; font.pixelSize: 14; color: app.ink
            }
        }
        Note {
            visible: pins.proposal !== ""
            text: "Current note:\n" + (pins.proposalBase || "(empty)")
        }
        Row {
            spacing: 8
            Btn {
                objectName: "applyPin"
                text: pins.proposal === "" ? "Apply removal" : "Apply"
                fill: app.green; ink: app.accentText; over: app.pressedGreen
                onClicked: {
                    const error = localChat.applyPin(pins.scope, pins.proposalBase, pins.proposal, pins.proposalModel)
                    if (error) pins.feedback = error
                    else {
                        pins.feedback = ""
                        pinRequest.clear()
                        pins.load()
                        app.toast("Pinned note updated")
                    }
                }
            }
            Btn {
                objectName: "discardPin"
                text: "Discard"; ink: app.sine
                onClicked: pins.reviewing = false
            }
        }
    }
}
