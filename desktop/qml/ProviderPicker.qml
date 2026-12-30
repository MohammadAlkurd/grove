import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Column {
    id: picker
    readonly property var store: app.modelSettings
    property bool editingMemory: false
    readonly property var selection: editingMemory ? store.memory : store.tutor
    property int providerIndex: -1
    property bool adding: false
    property bool customAdding: false
    property int requestId: -1
    property string problem: ""
    property var entries: []
    property bool keyConnected: false
    property int credentialsVersion: 0
    spacing: 10


    function providerVisible(item, index) {
        credentialsVersion
        if (!item.cloud) return true
        if (index === providerIndex) return true
        if (store.tutor.index === index) return true
        if (!store.prefs.shared && store.memory.index === index) return true
        if (typeof localChat === "undefined") return false
        return localChat.hasSessionKey(item.cloud) || localChat.isSaved(item.cloud)
    }
    function cloudAvailable(item, index) {
        return !!item.cloud && !providerVisible(item, index)
    }
    function browse(index) {
        adding = false
        customAdding = false
        providerIndex = index
        entries = []
        problem = ""
        cloudKey.clear()
        cloudAccount.clear()
        remember.checked = true
        const item = store.providers[index]
        keyConnected = !!item.cloud && typeof localChat !== "undefined" && localChat.hasSessionKey(item.cloud)
        if (typeof localChat === "undefined") {
            problem = "Use the Grove launcher to connect to a provider."
            return
        }
        if (item.cloud && !keyConnected) {
            requestId = -1
            problem = "Connect a key to list " + item.name + " models."
            return
        }
        requestId = localChat.lookup(item, "")
    }
    function addProvider() {
        const name = providerName.text.trim()
        const url = address.text.trim().match(/^http:\/\/([A-Za-z0-9.-]+):(\d{1,5})(\/v1)?\/?$/i)
        if (!name || !url || Number(url[2]) < 1 || Number(url[2]) > 65535) {
            problem = "Enter a name and an HTTP address with a port, such as http://192.168.1.20:1234/v1. Use /v1 for OpenAI-compatible servers."
            return
        }
        const host = url[1].toLowerCase()
        const item = {name, port: Number(url[2]), api: url[3] ? "openai" : "ollama"}
        if (host !== "localhost" && host !== "127.0.0.1") item.host = host
        if (store.providers.some(p => p.name.toLowerCase() === name.toLowerCase())) {
            problem = "That provider name is already in use."
            return
        }
        const next = store.providers.concat(item)
        store.prefs.providers = JSON.stringify(next)
        providerName.clear()
        address.clear()
        browse(next.length - 1)
    }
    function connectKey() {
        const item = store.providers[providerIndex]
        const value = cloudKey.text.trim()
        if (!item.cloud) return
        if (!value) {
            problem = "Enter a key first."
            return
        }
        problem = ""
        localChat.connectProvider(item.cloud, value, cloudAccount.text, remember.checked)
    }
    function forgetKey() {
        const item = store.providers[providerIndex]
        if (!item.cloud) return
        requestId = -1
        entries = []
        problem = ""
        localChat.forgetProvider(item.cloud)
    }
    Component.onCompleted: browse(selection.index)
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onCatalogReady(id, items, error) {
            if (id !== picker.requestId) return
            picker.requestId = -1
            picker.entries = items
            picker.problem = error ? (item.api === "ollama" ? "Start Ollama, then refresh."
                                    : "Cannot list models. Check the server and port. ") + (item.api === "ollama" ? "" : error)
                                    : items.length ? "" : "This server has no models."
        }
        function onCredentialsChanged(cloud, safeError) {
            picker.credentialsVersion += 1
            if (picker.providerIndex < 0) return
            const item = store.providers[picker.providerIndex]
            if (!item || item.cloud !== cloud) return
            if (safeError) {
                picker.problem = safeError
                return
            }
            cloudKey.clear()
            cloudAccount.clear()
            const wasConnected = picker.keyConnected
            picker.keyConnected = localChat.hasSessionKey(cloud)
            if (picker.keyConnected) picker.browse(picker.providerIndex)
            else if (wasConnected)
                picker.problem = "Key forgotten."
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
    RowLayout {
        width: parent.width
        Txt { Layout.fillWidth: true; text: "Provider"; weight: Font.DemiBold; size: 15 }
        Btn {
            objectName: "addProvider"
            text: picker.adding ? "Cancel" : "Add provider"; symbol: picker.adding ? "x" : "plus"
            size: 13; implicitHeight: 30; iconSize: 15; ink: app.green
            onClicked: {
                if (picker.adding) picker.browse(picker.providerIndex)
                else {
                    picker.requestId = -1
                    picker.problem = ""
                    picker.adding = true
                    picker.customAdding = false
                }
            }
        }
    }
    Column {
        visible: picker.adding && !picker.customAdding; width: parent.width; spacing: 3
        Repeater {
            model: store.providers
            Btn {
                required property int index
                required property var modelData
                objectName: "choose-" + (modelData.cloud || "local")
                width: parent.width; start: true; height: 39
                visible: picker.cloudAvailable(modelData, index)
                symbol: "cloud"; text: modelData.name
                hint: "Cloud provider"
                ink: app.ink; fill: "transparent"; trailing: "chevron-right"
                onClicked: picker.browse(index)
            }
        }
        Btn {
            objectName: "add-custom"
            width: parent.width; start: true; height: 39
            symbol: "server"; text: "Custom local server"
            hint: "Ollama or OpenAI-compatible"
            ink: app.ink; fill: "transparent"; trailing: "chevron-right"
            onClicked: {
                picker.customAdding = true
                providerName.forceActiveFocus()
            }
        }
    }
    Column {
        visible: picker.adding && picker.customAdding; width: parent.width; spacing: 9
        Input { id: providerName; objectName: "providerName"; placeholderText: "Provider name"; maximumLength: 32; onAccepted: address.forceActiveFocus() }
        Input { id: address; objectName: "providerAddress"; placeholderText: "http://192.168.1.20:1234/v1"; onAccepted: picker.addProvider() }
        Note { text: "Ollama: http://localhost:11434\nOpenAI-compatible (LM Studio): http://localhost:1234/v1\nAnother computer: use its IP address instead of localhost." }
        Btn { objectName: "saveCustom"; text: "Save and list models"; fill: app.green; ink: app.accentText; over: app.pressedGreen; onClicked: picker.addProvider() }
    }
    Column {
        width: parent.width; visible: !picker.adding; spacing: 3
        Repeater {
            model: store.providers
            Btn {
                required property int index
                required property var modelData
                objectName: "provider-" + index
                width: parent.width; start: true; height: 39
                visible: picker.providerVisible(modelData, index)
                symbol: modelData.cloud ? "cloud" : "server"; text: modelData.name
                hint: modelData.cloud ? "Cloud provider" : (modelData.api === "ollama" ? "Ollama" : "OpenAI compatible") + "  ·  " + (modelData.host ? modelData.host + ":" : "") + modelData.port
                ink: picker.providerIndex === index ? app.green : app.ink
                fill: picker.providerIndex === index ? app.mint : "transparent"
                trailing: "chevron-right"
                onClicked: picker.browse(index)
            }
        }
    }
    // A configured cloud provider is one compact row — status and Forget. The
    // connect form (inputs, notes, buttons) exists only while a key is missing:
    // either never added, or saved-but-could-not-unlock (then a short warning
    // replaces the first-time explanations).
    Column {
        id: cloudSection
        width: parent.width; spacing: 8
        visible: !picker.adding && picker.providerIndex >= 0 && !!store.providers[picker.providerIndex].cloud
        readonly property var cloudItem: picker.providerIndex >= 0 && picker.providerIndex < store.providers.length
            ? store.providers[picker.providerIndex] : ({})
        readonly property bool saved: {
            picker.credentialsVersion
            if (typeof localChat === "undefined") return false
            return !!cloudItem.cloud && localChat.isSaved(cloudItem.cloud)
        }
        readonly property bool configured: picker.keyConnected
        RowLayout {
            visible: cloudSection.configured
            width: parent.width
            Txt {
                Layout.fillWidth: true; size: 13; color: app.muted
                elide: Text.ElideRight; textFormat: Text.PlainText
                text: cloudSection.saved ? "Connected · saved on this device" : "Connected for this session"
            }
            Btn {
                objectName: "forgetCloud"
                text: "Forget"; size: 12; pad: 9; implicitHeight: 28; ink: app.sine
                onClicked: picker.forgetKey()
            }
        }
        Note {
            visible: !cloudSection.configured && cloudSection.saved
            text: "The saved credential could not be unlocked. Enter the key again, or Forget to remove the saved copy."
            color: app.sine
        }
        Note {
            objectName: "cloudPrivacyNote"
            visible: !cloudSection.configured && !cloudSection.saved
            text: "Cloud models receive your recent messages and attachments."
            color: app.sine
        }
        Note {
            objectName: "cloudHelpNote"
            visible: !cloudSection.configured && !cloudSection.saved
            text: cloudSection.cloudItem.cloud === "cloudflare" ? "Needs an API token and Account ID from your Cloudflare dashboard."
                : cloudSection.cloudItem.cloud === "openai" ? "Needs an API key from platform.openai.com."
                : cloudSection.cloudItem.cloud === "anthropic" ? "Needs an API key from console.anthropic.com."
                : ""
            color: app.sine
        }
        Input {
            id: cloudAccount
            objectName: "cloudAccount"
            visible: !cloudSection.configured && cloudSection.cloudItem.cloud === "cloudflare"
            placeholderText: "Cloudflare Account ID"
            inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
        }
        Input {
            id: cloudKey
            objectName: "cloudKey"
            visible: !cloudSection.configured
            placeholderText: "API key or token"
            echoMode: TextInput.Password
            inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
            onAccepted: picker.connectKey()
        }
        Check {
            id: remember
            objectName: "saveProvider"
            visible: !cloudSection.configured
            checked: true
            text: "Save on this device"
        }
        Note {
            visible: !cloudSection.configured && remember.checked && typeof localChat !== "undefined" && localChat.vaultUsesFileBackend()
            text: "No system wallet detected. The unlock key is a separate local file. Anyone with both files can read credentials."
            color: app.sine
        }
        Row {
            spacing: 8
            visible: !cloudSection.configured
            Btn {
                objectName: "connectCloud"
                text: remember.checked ? "Connect" : "Connect for session"
                fill: app.green; ink: app.accentText; over: app.pressedGreen
                enabled: cloudKey.text.trim().length > 0 && (typeof localChat === "undefined" || !localChat.vaultBusy)
                onClicked: picker.connectKey()
            }
            Btn {
                objectName: "forgetSavedCloud"
                text: "Forget"; visible: cloudSection.saved; ink: app.sine
                onClicked: picker.forgetKey()
            }
        }
    }
    // Local servers get the same treatment: one compact row with Forget, which
    // removes the server from the list entirely.
    RowLayout {
        width: parent.width
        visible: !picker.adding && picker.providerIndex >= 0
                 && !store.providers[picker.providerIndex].cloud
        Txt {
            Layout.fillWidth: true; size: 13; color: app.muted
            elide: Text.ElideRight; textFormat: Text.PlainText
            text: localForgetConfirm.confirming ? "Remove this server from the list?" : ""
        }
        Btn {
            id: localForgetConfirm
            property bool confirming: false
            objectName: "forgetLocal"
            text: confirming ? "Really forget?" : "Forget"
            size: 12; pad: 9; implicitHeight: 28; ink: app.sine
            onClicked: {
                if (!confirming) { confirming = true; return }
                confirming = false
                const removed = picker.providerIndex
                store.removeProvider(removed)
                picker.browse(Math.max(0, removed - 1))
            }
        }
    }
    RowLayout {
        width: parent.width; visible: !picker.adding
        Txt { Layout.fillWidth: true; text: picker.requestId < 0 ? "Models" : "Checking models…"; weight: Font.DemiBold; size: 15 }
        Btn {
            tip: "Refresh models"; symbol: "refresh-cw"; implicitHeight: 30; iconSize: 16; ink: app.muted
            enabled: picker.requestId < 0
            onClicked: { picker.browse(picker.providerIndex); store.refresh() }
        }
    }
    Note { visible: !!picker.problem; text: picker.problem; color: app.sine }
    Note {
        visible: !picker.adding && !picker.problem && !picker.editingMemory && !!store.error && picker.providerIndex === store.tutor.index
        text: "Current model unavailable: " + store.error
        color: app.sine
    }
    // big catalogs (OpenRouter especially) must not stretch the dialog — the
    // list caps at seven rows and scrolls past that
    ListView {
        width: parent.width
        visible: !picker.adding
        height: visible ? Math.min(contentHeight, 7 * 42) : 0
        clip: true
        spacing: 2
        model: picker.entries
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { width: 8; policy: ScrollBar.AsNeeded }
        delegate: Btn {
            required property var modelData
            objectName: "model-" + modelData.id
            width: ListView.view.width - 12; height: 40; start: true
            enabled: !modelData.unavailable && app.pendingChat === -1
            text: modelData.id; hint: modelData.unavailable; symbol: "cpu"
            trailing: picker.providerIndex === picker.selection.index && picker.selection.model === modelData.id ? "check" : ""
            ink: trailing ? app.green : app.ink
            onClicked: {
                store.select(picker.providerIndex, modelData.id, picker.editingMemory)
                if (!picker.editingMemory) app.dialog = ""
            }
        }
    }
    Check {
        objectName: "shareChatModel"
        text: "Use the chat model for memory"
        checked: store.prefs.shared
        onClicked: {
            store.prefs.shared = checked
            picker.editingMemory = !store.prefs.shared
            picker.browse(picker.selection.index)
        }
    }
    Row {
        spacing: 5; visible: !store.prefs.shared
        Btn {
            text: "Chat"; fill: !picker.editingMemory ? app.mint : "transparent"
            onClicked: { picker.editingMemory = false; picker.browse(picker.selection.index) }
        }
        Btn {
            text: "Memory agent"; fill: picker.editingMemory ? app.mint : "transparent"
            onClicked: { picker.editingMemory = true; picker.browse(picker.selection.index) }
        }
    }
    Note { visible: picker.editingMemory; text: "The memory selection is used only for memory-chat proposals; nothing is saved without Apply." }
    Rectangle { width: parent.width; height: 1; color: app.line }
}
