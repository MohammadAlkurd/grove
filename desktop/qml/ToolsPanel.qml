import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Tools settings: MCP servers the tutor may use. Adding always inspects
// first (nothing is written before Save); secrets go to the vault, never
// the config file.
Column {
    id: panel
    spacing: 14
    objectName: "toolsPanel"

    property var state: ({servers: [], error: "", installed: true})
    property string testResult: ""
    property string testServer: ""
    property bool adding: false
    property bool connecting: false
    property bool connected: false
    property var offered: []        // tools from inspect: {name, description, supported}
    property var picked: ({})       // tool name -> bool
    property string formError: ""
    property bool pasteMode: false

    function serverTitle(server) {
        const known = {web: "Web search", latex: "PDF creator", images: "Image search"}
        return known[server.name] || server.name
    }
    function readableTool(name) {
        const known = {create_pdf: "Create PDF", web_search_exa: "Search the web", web_fetch_exa: "Read a web page",
                       find_images: "Find pictures", fetch_image: "Fetch a picture"}
        if (known[name]) return known[name]
        const words = name.replace(/_/g, " ")
        return words.charAt(0).toUpperCase() + words.slice(1)
    }

    function refresh() { if (typeof localChat !== "undefined") state = localChat.mcpToolsState() }
    function isUrl() { return /^https?:\/\//.test(targetField.text.trim()) }

    function buildEntry(withSecrets) {
        const target = targetField.text.trim()
        const entry = {name: nameField.text.trim()}
        const secrets = {}
        if (isUrl()) {
            entry.url = target
            const headerKeys = {}
            for (let i = 0; i < keyModel.count; i++) {
                const row = keyModel.get(i)
                if (!row.keyName.trim()) continue
                const header = (row.header || "").trim() || row.keyName.toLowerCase().replace(/_/g, "-")
                headerKeys[header] = row.keyName.trim()
                if (withSecrets && row.keyValue) secrets[row.keyName.trim()] = row.keyValue
            }
            if (Object.keys(headerKeys).length) entry.headerKeys = headerKeys
        } else {
            entry.command = target
            const args = argsEdit.text.split("\n").map(a => a.replace(/\s+$/, "")).filter(a => a.length)
            if (args.length) entry.args = args
            const keys = []
            for (let i = 0; i < keyModel.count; i++) {
                const row = keyModel.get(i)
                if (!row.keyName.trim()) continue
                keys.push(row.keyName.trim())
                if (withSecrets && row.keyValue) secrets[row.keyName.trim()] = row.keyValue
            }
            if (keys.length) entry.envKeys = keys
        }
        if (withSecrets && Object.keys(secrets).length) entry.secretValues = secrets
        const tools = []
        for (const tool of panel.offered) if (panel.picked[tool.name]) tools.push(tool.name)
        entry.tools = tools
        return entry
    }

    function resetForm() {
        panel.adding = false
        panel.connected = false
        panel.connecting = false
        panel.offered = []
        panel.picked = {}
        panel.formError = ""
        nameField.text = ""
        targetField.text = ""
        argsEdit.text = ""
        pasteEdit.text = ""
        keyModel.clear()
    }

    Component.onCompleted: refresh()

    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onMcpToolsChanged() { panel.refresh() }
        function onMcpInspectResult(purpose, result) {
            if (purpose === "add") {
                panel.connecting = false
                if (result.error) {
                    panel.formError = result.error
                    panel.connected = false
                    panel.offered = []
                } else {
                    panel.formError = ""
                    panel.connected = true
                    panel.offered = result.tools || []
                    const chosen = {}
                    for (const tool of panel.offered) chosen[tool.name] = tool.supported
                    panel.picked = chosen
                }
            } else if (purpose.indexOf("test:") === 0) {
                const name = purpose.slice(5)
                panel.testServer = name
                if (result.error) {
                    panel.testResult = "Failed: " + result.error
                } else {
                    const tools = result.tools || []
                    const yes = tools.filter(t => t.supported).length
                    panel.testResult = tools.length
                        ? "Connected — " + yes + " of " + tools.length + " tool(s) usable: "
                          + tools.map(t => t.name).join(", ")
                        : "Connected, but the server offers no tools."
                }
                panel.refresh()
            }
        }
    }

    component Body: Txt {
        width: panel.width; color: app.muted; wrapMode: Text.Wrap
        lineHeight: 1.25; size: 13; textFormat: Text.PlainText
    }
    component Field: TextField {
        width: panel.width - 24; height: 38; leftPadding: 10
        font.family: app.sans; font.pixelSize: 13; color: app.ink
        placeholderTextColor: app.muted
        background: Rectangle { color: app.inset; border.color: parent.activeFocus ? app.green : app.line; radius: 8 }
    }

    // ---- invalid existing config: shown, never overwritten --------------------
    Rectangle {
        visible: !!panel.state.error
        width: panel.width; radius: 10; color: app.dark ? "#3A2323" : "#FBEAEA"
        border.color: app.sine
        height: errText.implicitHeight + 18
        Txt {
            id: errText
            x: 10; y: 9; width: parent.width - 20
            text: panel.state.error; color: app.sine; size: 13
            wrapMode: Text.Wrap; textFormat: Text.PlainText
        }
    }
    Body {
        visible: !panel.state.installed
        text: "MCP support is not installed. Run: " + (typeof localChat !== "undefined" ? localChat.mcpInstallHint() : "")
        color: app.sine
    }

    // ---- configured servers (hidden while the add form is open — the form ----
    // ---- needs the room and the cards are not part of the decision) -----------
    Repeater {
        model: panel.adding ? [] : (panel.state.servers || [])
        delegate: Rectangle {
            id: serverCard
            required property var modelData
            width: panel.width; radius: 12
            color: app.dark ? "#1C1F1C" : "#F4F6F2"
            border.color: app.line
            height: serverCol.implicitHeight + 20
            property bool confirming: false
            Column {
                id: serverCol
                x: 12; y: 10; width: parent.width - 24; spacing: 6
                RowLayout {
                    width: parent.width
                    Txt {
                        text: panel.serverTitle(serverCard.modelData); weight: Font.DemiBold; size: 14
                        elide: Text.ElideRight
                    }
                    Txt {
                        text: serverCard.modelData.host; size: 12; color: app.muted
                        elide: Text.ElideRight; Layout.fillWidth: true
                        horizontalAlignment: Text.AlignRight
                    }
                    Btn {
                        objectName: "testServer-" + serverCard.modelData.name
                        text: "Test"; size: 12; pad: 9; implicitHeight: 28
                        onClicked: {
                            panel.testResult = ""
                            panel.testServer = serverCard.modelData.name
                            localChat.mcpTestServer(serverCard.modelData.name)
                        }
                    }
                    Btn {
                        objectName: "removeServer-" + serverCard.modelData.name
                        text: serverCard.confirming ? "Really remove?" : "Remove"
                        size: 12; pad: 9; implicitHeight: 28; ink: app.muted
                        onClicked: {
                            if (serverCard.confirming) {
                                panel.formError = localChat.mcpRemoveServer(serverCard.modelData.name) || ""
                                serverCard.confirming = false
                            } else {
                                serverCard.confirming = true
                            }
                        }
                    }
                    Btn {
                        visible: serverCard.confirming
                        text: "Keep"; size: 12; pad: 9; implicitHeight: 28
                        onClicked: serverCard.confirming = false
                    }
                }
                Txt {
                    visible: serverCard.confirming
                    text: "Removing also deletes its keys and approvals."
                    size: 12; color: app.muted
                }
                Repeater {
                    model: serverCard.modelData.tools
                    delegate: Check {
                        required property var modelData
                        objectName: "toolbox-" + serverCard.modelData.name + "-" + modelData.name
                        text: panel.readableTool(modelData.name)
                        tip: modelData.description || ""
                        checked: !!modelData.enabled
                        onClicked: panel.formError =
                            localChat.mcpToggleTool(serverCard.modelData.name, modelData.name, checked) || ""
                    }
                }
                Txt {
                    visible: panel.testServer === serverCard.modelData.name && !!panel.testResult
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: panel.testResult; size: 12
                    color: panel.testResult.indexOf("Failed") === 0 ? app.sine : app.green
                }
            }
        }
    }
    Txt {
        visible: (panel.state.servers || []).length === 0 && !panel.state.error
        objectName: "toolsEmpty"
        text: "No tools yet. Add one below."
        size: 13; color: app.muted; width: panel.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
    }

    // ---- one-click presets ------------------------------------------------------
    Repeater {
        model: panel.adding || typeof localChat === "undefined" ? [] : localChat.mcpPresets()
        delegate: Rectangle {
            required property var modelData
            visible: !(panel.state.servers || []).some(s => s.name === modelData.name)
            width: panel.width; radius: 12
            color: "transparent"; border.color: app.line
            height: presetCol.implicitHeight + 18
            Column {
                id: presetCol
                x: 11; y: 9; width: parent.width - 22; spacing: 5
                RowLayout {
                    width: parent.width
                    Txt { text: modelData.title; weight: Font.DemiBold; size: 14; Layout.fillWidth: true }
                    Btn {
                        objectName: "preset-" + modelData.key
                        text: "Add"; size: 12; pad: 10; ink: app.accentText; fill: app.green
                        onClicked: panel.formError = localChat.mcpAddPreset(modelData.key) || ""
                    }
                }
                Txt {
                    width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: modelData.text; size: 12; color: app.muted
                }
            }
        }
    }

    // ---- add another -------------------------------------------------------------
    Btn {
        visible: !panel.adding
        objectName: "addAnother"
        width: panel.width; start: true; symbol: "plus"
        text: "Custom server"
        onClicked: panel.adding = true
    }

    Rectangle {
        visible: panel.adding
        width: panel.width; radius: 12
        color: "transparent"; border.color: app.line
        height: addCol.implicitHeight + 20
        Column {
            id: addCol
            x: 12; y: 10; width: parent.width - 24; spacing: 9
            RowLayout {
                width: parent.width
                Txt { text: "Custom server"; weight: Font.DemiBold; size: 14; Layout.fillWidth: true }
                Btn {
                    objectName: "pasteSwap"
                    text: panel.pasteMode ? "Fill in fields instead" : "Paste a configuration"
                    size: 12; pad: 4; ink: app.muted
                    onClicked: panel.pasteMode = !panel.pasteMode
                }
            }

            Txt { visible: panel.pasteMode; text: "Paste a configuration"; size: 12; color: app.muted }
            Rectangle {
                visible: panel.pasteMode
                width: parent.width; radius: 8; color: app.inset; border.color: app.line
                height: visible ? 64 : 0
                Flickable {
                    anchors.fill: parent; anchors.margins: 6; clip: true
                    contentHeight: pasteEdit.implicitHeight
                    TextEdit {
                        id: pasteEdit
                        objectName: "pasteConfig"
                        width: parent.width
                        wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                        font.family: "monospace"; font.pixelSize: 11; color: app.ink
                        selectByMouse: true
                    }
                }
            }
            Btn {
                visible: panel.pasteMode
                objectName: "parsePaste"
                text: "Use pasted configuration"; size: 12; pad: 9
                enabled: !!pasteEdit.text.trim()
                onClicked: {
                    const result = localChat.mcpPasteConfig(pasteEdit.text)
                    if (result.error) { panel.formError = result.error; return }
                    panel.formError = ""
                    const first = (result.entries || [])[0]
                    if (!first) { panel.formError = "No servers found."; return }
                    nameField.text = first.name
                    const server = first.server || {}
                    targetField.text = server.url || server.command || ""
                    argsEdit.text = (server.args || []).join("\n")
                    keyModel.clear()
                    for (const key of first.keyNames || [])
                        keyModel.append({keyName: key, keyValue: "",
                                         header: key.toLowerCase().replace(/_/g, "-")})
                }
            }

            Txt { visible: !panel.pasteMode; text: "Name"; size: 12; color: app.muted }
            Field { visible: !panel.pasteMode; id: nameField; objectName: "serverName"; placeholderText: "web" }
            Txt { visible: !panel.pasteMode; text: "Command or URL"; size: 12; color: app.muted }
            Field {
                visible: !panel.pasteMode
                id: targetField; objectName: "serverTarget"
                placeholderText: "https://example.com/mcp  or  /absolute/path/to/program"
            }
            Txt { visible: !panel.pasteMode && !panel.isUrl(); text: "Arguments, one per line"; size: 12; color: app.muted }
            Rectangle {
                visible: !panel.pasteMode && !panel.isUrl()
                width: parent.width; radius: 8; color: app.inset; border.color: app.line
                height: visible ? 56 : 0
                Flickable {
                    anchors.fill: parent; anchors.margins: 6; clip: true
                    contentHeight: argsEdit.implicitHeight
                    TextEdit {
                        id: argsEdit
                        objectName: "serverArgs"
                        width: parent.width; textFormat: TextEdit.PlainText
                        font.family: "monospace"; font.pixelSize: 11; color: app.ink
                        selectByMouse: true
                    }
                }
            }

            Txt { visible: !panel.pasteMode
                  text: "Keys (name and value; values are stored in the vault, never in the file)"
                  size: 12; color: app.muted; width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText }
            ListModel { id: keyModel }
            Repeater {
                model: panel.pasteMode ? 0 : keyModel
                delegate: RowLayout {
                    required property string keyName
                    required property string keyValue
                    required property string header
                    required property int index
                    width: parent.width; spacing: 6
                    TextField {
                        objectName: "keyName" + index
                        Layout.preferredWidth: 140; height: 34; leftPadding: 8
                        text: keyName
                        placeholderText: "KEY_NAME"; placeholderTextColor: app.muted
                        font.family: app.sans; font.pixelSize: 12; color: app.ink
                        background: Rectangle { color: app.inset; border.color: app.line; radius: 7 }
                        onTextChanged: keyModel.setProperty(index, "keyName", text)
                    }
                    TextField {
                        objectName: "keyValue" + index
                        Layout.fillWidth: true; height: 34; leftPadding: 8
                        text: keyValue
                        placeholderText: "value — never shown again"; placeholderTextColor: app.muted
                        echoMode: TextInput.Password
                        inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText
                        font.family: app.sans; font.pixelSize: 12; color: app.ink
                        background: Rectangle { color: app.inset; border.color: app.line; radius: 7 }
                        onTextChanged: keyModel.setProperty(index, "keyValue", text)
                    }
                    TextField {
                        visible: panel.isUrl()
                        objectName: "keyHeader" + index
                        Layout.preferredWidth: 110; height: 34; leftPadding: 8
                        text: header
                        placeholderText: "header"; placeholderTextColor: app.muted
                        font.family: app.sans; font.pixelSize: 12; color: app.ink
                        background: Rectangle { color: app.inset; border.color: app.line; radius: 7 }
                        onTextChanged: keyModel.setProperty(index, "header", text)
                    }
                }
            }
            Btn {
                visible: !panel.pasteMode
                objectName: "addKeyRow"
                text: "Add a key"; size: 12; pad: 9; symbol: "plus"
                onClicked: keyModel.append({keyName: "", keyValue: "", header: ""})
            }

            Txt {
                visible: !panel.isUrl() && !!targetField.text.trim()
                objectName: "commandWarning"
                width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                text: "This runs a program on your computer. Only add servers you trust."
                size: 12; color: app.sine
            }

            Row {
                spacing: 8
                Btn {
                    objectName: "connectServer"
                    text: panel.connecting ? "Connecting…" : "Connect"
                    size: 13; pad: 11; ink: app.accentText; fill: app.green
                    enabled: !panel.connecting && !!nameField.text.trim() && !!targetField.text.trim()
                    onClicked: {
                        panel.formError = ""
                        panel.connected = false
                        panel.connecting = true
                        localChat.mcpInspectCandidate(panel.buildEntry(false))
                    }
                }
                Btn {
                    visible: panel.connected
                    objectName: "saveServer"
                    text: "Save"; size: 13; pad: 11; ink: app.accentText; fill: app.green
                    enabled: panel.offered.some(t => panel.picked[t.name])
                    onClicked: {
                        const error = localChat.mcpSaveServer(panel.buildEntry(true))
                        if (error) { panel.formError = error; return }
                        panel.resetForm()
                    }
                }
                Btn {
                    objectName: "cancelAdd"
                    text: "Cancel"; size: 12; pad: 9
                    onClicked: panel.resetForm()
                }
            }

            Repeater {
                model: panel.connected ? panel.offered : []
                delegate: Check {
                    required property var modelData
                    objectName: "offer-" + modelData.name
                    text: panel.readableTool(modelData.name)
                    tip: modelData.supported ? (modelData.description || "")
                        : "Uses a schema Grove cannot validate"
                    enabled: !!modelData.supported
                    checked: !!panel.picked[modelData.name]
                    onClicked: {
                        const next = Object.assign({}, panel.picked)
                        next[modelData.name] = checked
                        panel.picked = next
                    }
                }
            }
            Txt {
                visible: panel.connected && panel.offered.length === 0
                text: "The server offers no tools."
                size: 12; color: app.muted
            }
            Txt {
                visible: !!panel.formError
                objectName: "toolsFormError"
                width: parent.width; wrapMode: Text.Wrap; textFormat: Text.PlainText
                text: panel.formError; size: 12; color: app.sine
            }
        }
    }
}
