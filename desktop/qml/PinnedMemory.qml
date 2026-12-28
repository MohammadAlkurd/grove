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
    property string feedback: ""
    readonly property bool dirty: editor.text !== loadedNote
    readonly property var memoryProvider: store.providers[store.memory.index] || ({})
    spacing: 10

    function load() {
        if (typeof localChat === "undefined") return
        loadedNote = localChat.pinnedNote(scope)
        editor.text = loadedNote
        feedback = ""
    }
    onScopeChanged: load()
    Component.onCompleted: load()
    component Note: Txt {
        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 13
        lineHeight: 1.2; textFormat: Text.PlainText
    }

    Txt { text: "Pinned memory"; weight: Font.DemiBold; size: 15 }
    Note {
        text: "A short note Grove reads with every message."
            + (pins.memoryProvider.cloud ? " It is sent to " + pins.memoryProvider.name + "." : "")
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
                enabled: !pins.dirty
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
            visible: pins.dirty
            text: "Discard"; ink: app.sine
            onClicked: pins.load()
        }
        Txt {
            visible: pins.dirty; height: 30
            text: "Unsaved changes"; color: app.sine; size: 13
        }
    }
    Note {
        visible: !!pins.feedback
        text: pins.feedback; color: app.sine
    }
    Note { text: "To have a model rewrite it, ask in the Memory chat." }
}
