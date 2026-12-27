import QtQuick
import QtCore

QtObject {
    id: store
    objectName: "modelSettings"
    property var overrideSelection: null
    property SavedModels prefs: SavedModels { location: app.preferencesUrl }
    component SavedModels: Settings {
        category: "Models"
        property string providers: JSON.stringify([
            {name: "Ollama", api: "ollama", port: 11434},
            {name: "Ollama Labs", api: "ollama", port: 11435}
        ])
        property string tutor: JSON.stringify({index: 1, model: "qwen3.5:4b-q8_0"})
        property string memory: ""
        property bool shared: true
        property string efforts: "{}"
        property string nativeCalls: "{}"
    }
    readonly property var cloudProviders: [
        {name: "Gemini", api: "openai", cloud: "gemini", port: 0},
        {name: "OpenAI", api: "openai", cloud: "openai", port: 0},
        {name: "Anthropic", api: "anthropic", cloud: "anthropic", port: 0},
        {name: "OpenRouter", api: "openai", cloud: "openrouter", port: 0},
        {name: "Cloudflare Workers AI", api: "openai", cloud: "cloudflare", port: 0}
    ]
    readonly property var providers: JSON.parse(prefs.providers)
    readonly property var tutor: JSON.parse(prefs.tutor)
    readonly property var memory: prefs.shared || !prefs.memory ? tutor : JSON.parse(prefs.memory)
    readonly property var provider: overrideSelection ? overrideSelection.provider : providers[tutor.index]
    readonly property string model: overrideSelection ? overrideSelection.model : tutor.model
    function keyFor(providerValue, modelId) {
        return providerValue.cloud
            ? JSON.stringify([providerValue.api, "cloud", providerValue.cloud, modelId])
            : JSON.stringify([providerValue.api, providerValue.port, modelId])
    }
    readonly property string key: keyFor(provider, model)
    property int requestId: -1
    property bool ready: false
    property string error: ""
    property string checkReport: ""
    property bool checksRunning: false
    property string checkStatus: ""
    property int resumeCase: 0
    property string runKey: ""
    readonly property string checkKey: JSON.stringify([key, effort])
    property var options: []
    property string vision: "unknown"
    property bool toolSupport: false
    readonly property bool namedEffort: options.some(option => typeof option === "string")
    readonly property var effort: {
        if (overrideSelection) return overrideSelection.think
        const savedEfforts = JSON.parse(prefs.efforts)
        if (Object.prototype.hasOwnProperty.call(savedEfforts, key)) {
            const saved = savedEfforts[key]
            if (saved === null || options.includes(saved)) return saved
        }
        if (options.includes(true)) return true
        return options.includes(false) ? false : null
    }
    function nativeToolsFor(providerValue, modelId) {
        const saved = JSON.parse(prefs.nativeCalls)[keyFor(providerValue, modelId)]
        return typeof saved === "boolean" ? saved : true
    }
    readonly property bool nativeTools: {
        if (!toolSupport) return false
        if (overrideSelection && typeof overrideSelection.nativeTools === "boolean") return overrideSelection.nativeTools
        return nativeToolsFor(provider, model)
    }
    function label(value) {
        if (value == null) return "Default"
        if (typeof value === "boolean") return value ? "On" : "Off"
        if (value === "xhigh") return "Extra high"
        return value.charAt(0).toUpperCase() + value.slice(1)
    }
    function setEffort(value) {
        const saved = JSON.parse(prefs.efforts)
        saved[key] = value
        prefs.efforts = JSON.stringify(saved)
    }
    function setNativeTools(value) {
        const saved = JSON.parse(prefs.nativeCalls)
        saved[key] = !!value
        prefs.nativeCalls = JSON.stringify(saved)
    }
    function select(index, modelId, forMemory) {
        const selection = JSON.stringify({index: index, model: modelId})
        if (forMemory) prefs.memory = selection
        else {
            prefs.tutor = selection
            refresh()
        }
    }
    function removeProvider(index) {
        // removal shifts every later index, so the stored selections shift
        // with it; a selection pointing at the removed entry falls back to
        // the first provider (its model string survives either way)
        const list = JSON.parse(prefs.providers)
        if (index < 0 || index >= list.length) return
        list.splice(index, 1)
        prefs.providers = JSON.stringify(list)
        for (const key of ["tutor", "memory"]) {
            const raw = prefs[key]
            if (!raw) continue
            const sel = JSON.parse(raw)
            if (sel.index === index) sel.index = 0
            else if (sel.index > index) sel.index -= 1
            prefs[key] = JSON.stringify(sel)
        }
        refresh()
    }
    function refresh() {
        options = []
        ready = false
        error = ""
        if (typeof localChat !== "undefined") requestId = localChat.lookup(provider, model)
    }
    function migrateCloudProviders() {
        const current = JSON.parse(prefs.providers)
        const next = current.slice()
        for (const builtin of cloudProviders) {
            if (!next.some(provider => provider.cloud === builtin.cloud)) next.push(Object.assign({}, builtin))
        }
        if (next.length !== current.length) prefs.providers = JSON.stringify(next)
    }
    Component.onCompleted: {
        migrateCloudProviders()
        refresh()
    }
    property Connections response: Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onCatalogReady(id, entries, problem) {
            if (id !== store.requestId) return
            store.requestId = -1
            store.error = problem
            store.ready = entries.length > 0 && !problem
            store.options = store.ready ? entries[0].options : []
            store.vision = store.ready && entries[0].vision === true ? "yes"
                : entries.length && entries[0].vision === false ? "no" : "unknown"
            store.toolSupport = store.ready && entries[0].tools === true
        }
        function onCheckUpdate(text, done) {
            store.checkReport = text
            store.checksRunning = !done
        }
        function onCheckStatus(status) {
            store.checkStatus = status
            if (status.indexOf("Running ") === 0) store.checksRunning = true
        }
        function onCheckResume(caseNumber) {
            store.resumeCase = caseNumber
        }
        function onCredentialsChanged(cloud, safeError) {
            if (!safeError && store.provider.cloud === cloud) store.refresh()
        }
    }
}
