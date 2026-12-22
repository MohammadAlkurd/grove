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
    readonly property bool canResume: store.resumeCase > 0 && store.runKey === store.checkKey
    signal revealChecks()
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
        const url = address.text.trim().match(/^http:\/\/(?:127\.0\.0\.1|localhost):(\d{1,5})(\/v1)?\/?$/i)
        if (!name || !url || Number(url[1]) < 1 || Number(url[1]) > 65535) {
            problem = "Enter a name and a local HTTP address with a port. Use /v1 for OpenAI-compatible servers."
            return
        }
        const item = {name, port: Number(url[1]), api: url[2] ? "openai" : "ollama"}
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
    Component.onDestruction: if (store.checksRunning && typeof localChat !== "undefined") localChat.stopChecks()
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onCatalogReady(id, items, error) {
            if (id !== picker.requestId) return
            picker.requestId = -1
            picker.entries = items
            picker.problem = error ? "Cannot list models. Check the server and port. " + error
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
                picker.problem = "Key forgotten. Any running prompt checks for this provider were cancelled; cloud results already in flight are ignored."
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
        Note { text: "Six synthetic requests only; no chat, personal data or memory store." }
        Row {
            spacing: 8
            Btn {
                objectName: "resumePromptChecks"
                text: "Resume from case " + store.resumeCase
                visible: picker.canResume
                enabled: app.pendingChat === -1 && !store.checksRunning && store.ready
                implicitHeight: 32; size: 13; ink: app.green
                onClicked: {
                    store.checkStatus = "Running..."
                    store.checksRunning = true
                    picker.revealChecks()
                    localChat.resumeChecks(store.provider, store.model, store.effort)
                }
            }
            Btn {
                objectName: "runPromptChecks"
                text: store.checksRunning ? (store.checkStatus || "Running...") : picker.canResume ? "Start over" : "Run 6 prompt checks"
                symbol: "check-check"; fill: app.green; ink: app.accentText; over: app.pressedGreen
                implicitHeight: 32; size: 13
                enabled: app.pendingChat === -1 && !store.checksRunning && store.ready
                onClicked: {
                    store.checkReport = ""
                    store.checkStatus = "Running..."
                    store.checksRunning = true
                    picker.revealChecks()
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
            width: parent.width; height: 190; clip: true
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
    Rectangle { width: parent.width; height: 1; color: app.line }

    Note { text: "Local servers run separately; Grove never starts or stops them. Cloud keys are optional and manual." }
    Btn {
        width: parent.width; height: 40; start: true
        text: "Use the chat model for memory"; symbol: "layers-3"; trailing: store.prefs.shared ? "check" : ""
        fill: store.prefs.shared ? app.mint : app.hover; ink: app.green
        onClicked: {
            store.prefs.shared = !store.prefs.shared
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
        Input { id: address; objectName: "providerAddress"; placeholderText: "http://localhost:1234/v1"; onAccepted: picker.addProvider() }
        Note { text: "Ollama: http://localhost:11434\nOpenAI-compatible: http://localhost:1234/v1" }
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
                hint: modelData.cloud ? "Cloud provider" : (modelData.api === "ollama" ? "Ollama" : "OpenAI compatible") + "  ·  " + modelData.port
                ink: picker.providerIndex === index ? app.green : app.ink
                fill: picker.providerIndex === index ? app.mint : "transparent"
                trailing: "chevron-right"
                onClicked: picker.browse(index)
            }
        }
    }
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
        Note {
            text: "Cloud chat sends recent messages and selected attachments to the provider. OpenRouter free-tier use may be logged or used under its terms; Gemini free access is not promised."
            color: app.sine
        }
        Note {
            visible: cloudSection.cloudItem.cloud === "cloudflare"
            text: "Workers AI uses an API token and Account ID from your Cloudflare dashboard. Free daily limits apply; paid accounts may incur charges."
            color: app.sine
        }
        Input {
            id: cloudAccount
            objectName: "cloudAccount"
            visible: cloudSection.cloudItem.cloud === "cloudflare"
            placeholderText: "Cloudflare Account ID"
            inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
        }
        Input {
            id: cloudKey
            objectName: "cloudKey"
            placeholderText: "API key or token"
            echoMode: TextInput.Password
            inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
            onAccepted: picker.connectKey()
        }
        CheckBox {
            id: remember
            objectName: "saveProvider"
            checked: true
            text: "Save on this device"
            font.family: app.sans; font.pixelSize: 13
        }
        Note {
            visible: remember.checked && typeof localChat !== "undefined" && localChat.vaultUsesFileBackend()
            text: "No system wallet detected. The unlock key is a separate local file. Anyone with both files can read credentials."
            color: app.sine
        }
        Row {
            spacing: 8
            Btn {
                objectName: "connectCloud"
                text: remember.checked ? "Connect" : "Connect for session"
                fill: app.green; ink: app.accentText; over: app.pressedGreen
                enabled: cloudKey.text.trim().length > 0 && (typeof localChat === "undefined" || !localChat.vaultBusy)
                onClicked: picker.connectKey()
            }
            Btn {
                objectName: "forgetCloud"
                text: "Forget"; visible: picker.keyConnected || cloudSection.saved; ink: app.sine
                onClicked: picker.forgetKey()
            }
        }
        Note {
            visible: picker.keyConnected
            text: cloudSection.saved
                ? "Connected. An encrypted copy is saved on this device and restored when Grove starts."
                : "Connected for this session only. The key is cleared when Grove closes."
        }
        Note {
            visible: !picker.keyConnected && cloudSection.saved
            text: "An encrypted credential is saved on this device but could not be unlocked. You can enter the key again, or use Forget to remove the saved copy."
            color: app.sine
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
    Column {
        width: parent.width; visible: !picker.adding; spacing: 2
        Repeater {
            model: picker.entries
            Btn {
                required property var modelData
                objectName: "model-" + modelData.id
                width: parent.width; height: 40; start: true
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
    }
}
