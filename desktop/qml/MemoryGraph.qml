import QtQuick
import QtQuick.Controls.Basic

Column {
    id: graph
    spacing: 8
    width: parent.width
    property var mapData: ({nodes: [], edges: []})
    property string selected: "root"
    property var backStack: []
    property bool full: false
    property real zoom: 1.0
    property point panOffset: Qt.point(0, 0)
    property var selectedNode: ({})
    property string hoveredId: ""
    property real viewportHeight: 420
    readonly property var nodeById: {
        const out = {}
        for (const n of mapData.nodes) out[n.id] = n
        return out
    }

    function computeNeighbors() {
        const out = {}
        for (const n of mapData.nodes) out[n.id] = []
        for (const e of mapData.edges) {
            if (out[e.parent] && out[e.child]) {
                out[e.parent].push(e.child)
                out[e.child].push(e.parent)
            }
        }
        return out
    }

    function refresh() {
        if (typeof localChat === "undefined") return
        mapData = localChat.memoryMap()
        const ids = {}
        for (const n of mapData.nodes) ids[n.id] = true
        if (!ids[selected]) {
            selected = "root"
            backStack = []
        } else {
            backStack = backStack.filter(id => ids[id])
        }
        selectedNode = localChat.memoryNode(selected) || ({})
        computeWorld()
        computeRings()
    }
    Component.onCompleted: refresh()
    Connections {
        target: typeof localChat === "undefined" ? null : localChat
        function onMemoryChanged() { if (graph.visible) graph.refresh() }
    }
    onVisibleChanged: {
        if (visible) refresh()
        else hoveredId = ""
    }

    function focusNode(id) {
        if (id === selected) return
        backStack.push(selected)
        if (backStack.length > 30) backStack.shift()
        backStack = backStack.slice()
        selected = id
    }
    function goBack() {
        if (!backStack.length) return
        const copy = backStack.slice()
        const dest = copy.pop()
        backStack = copy
        selected = dest
    }
    function goRoot() {
        if (selected === "root") return
        backStack = backStack.concat([selected])
        selected = "root"
    }
    onSelectedChanged: {
        editing = ""; confirmDelete = false; editError = ""
        if (typeof localChat !== "undefined")
            selectedNode = localChat.memoryNode(selected) || ({})
        computeRings()
    }

    // ---- stable world layout: radial BFS tree, positions never move on selection ----
    property var world: ({})
    function computeWorld() {
        const neighbors = computeNeighbors()
        const out = {}
        const parent = {root: null}
        const depth = {root: 0}
        const order = ["root"]
        for (let i = 0; i < order.length; i++) {
            for (const n of (neighbors[order[i]] || []).slice().sort()) {
                if (n in parent) continue
                parent[n] = order[i]
                depth[n] = depth[order[i]] + 1
                order.push(n)
            }
        }
        const treeChildren = {}
        for (const id in parent) {
            if (parent[id] === null) continue
            if (!treeChildren[parent[id]]) treeChildren[parent[id]] = []
            treeChildren[parent[id]].push(id)
        }
        function subtreeSize(id) {
            let total = 1
            for (const c of (treeChildren[id] || [])) total += subtreeSize(c)
            return total
        }
        out["root"] = {x: 0, y: 0}
        function placeSubtree(id, startAngle, endAngle, parentBearing) {
            if (id !== "root") {
                // distribute proportionally across a bounded sector around the
                // parent's outward bearing so wide families stay legible and in view
                let mid = (startAngle + endAngle) / 2
                if (parentBearing !== undefined) {
                    const half = Math.min(1.0, (endAngle - startAngle) / 2)
                    mid = parentBearing + (mid - parentBearing) * (half / Math.max((endAngle - startAngle) / 2, 1e-6))
                }
                out[id] = {
                    x: depth[id] * 145 * Math.cos(mid),
                    y: depth[id] * 92 * Math.sin(mid),
                    bearing: mid
                }
            }
            const kids = (treeChildren[id] || []).slice().sort()
            if (id === "root") {
                // equal sector per root child
                const step = kids.length ? (endAngle - startAngle) / kids.length : 0
                kids.forEach((c, i) => {
                    placeSubtree(c, startAngle + i * step, startAngle + (i + 1) * step, undefined)
                })
                return
            }
            const bearing = out[id].bearing
            const total = kids.reduce((acc, c) => acc + subtreeSize(c), 0)
            let cursor = startAngle
            for (const c of kids) {
                const share = total ? (endAngle - startAngle) * subtreeSize(c) / total : 0
                placeSubtree(c, cursor, cursor + share, bearing)
                cursor += share
            }
        }
        if ("root" in parent) placeSubtree("root", 0, 2 * Math.PI, undefined)
        let fallback = 0
        for (const n of mapData.nodes) {
            if (!out[n.id]) {
                out[n.id] = {x: fallback * 24 - 40, y: 0, bearing: 0}
                fallback++
            }
        }
        world = out
        links.requestPaint()
    }

    // fit scale for the full view: whole world bounds inside the viewport with padding
    readonly property real fitScale: {
        let minX = 0, maxX = 0, minY = 0, maxY = 0, any = false
        for (const id in world) {
            any = true
            minX = Math.min(minX, world[id].x); maxX = Math.max(maxX, world[id].x)
            minY = Math.min(minY, world[id].y); maxY = Math.max(maxY, world[id].y)
        }
        if (!any || area.width < 10 || area.height < 10) return 1.0
        // fit the maximum absolute extents so asymmetric maps stay inside the view
        const extX = Math.max(Math.abs(minX), Math.abs(maxX)) + 105
        const extY = Math.max(Math.abs(minY), Math.abs(maxY)) + 50
        return Math.min((area.width / 2 - 15) / Math.max(extX, 1), (area.height / 2 - 15) / Math.max(extY, 1), 1.0)
    }
    readonly property real viewScale: full ? fitScale * zoom : 1.0

    // camera: focus mode tracks the selected node's fixed world position, full mode pans freely
    property real cameraX: full ? area.width / 2 + panOffset.x : area.width / 2 - ((world[selected] || {x: 0}).x)
    property real cameraY: full ? area.height / 2 + panOffset.y : area.height / 2 - ((world[selected] || {y: 0}).y)
    Behavior on cameraX { enabled: !graph.full; NumberAnimation { duration: 360; easing.type: Easing.InOutCubic } }
    Behavior on cameraY { enabled: !graph.full; NumberAnimation { duration: 360; easing.type: Easing.InOutCubic } }

    // rings: bidirectional graph distance from the selected node (0 selected, 1 neighbors, 2 second hops)
    property var rings: ({})
    property var childOfSelected: ({})
    function computeRings() {
        const neighbors = computeNeighbors()
        const out = {}
        out[selected] = 0
        const frontier = [selected]
        for (let ring = 1; ring <= 2; ring++) {
            const next = []
            for (const id of frontier) {
                for (const n of (neighbors[id] || [])) {
                    if (n in out) continue
                    out[n] = ring
                    next.push(n)
                }
            }
            frontier.splice(0, frontier.length, ...next)
        }
        rings = out
        const kids = {}
        for (const e of mapData.edges) {
            if (e.parent === selected) kids[e.child] = true
        }
        childOfSelected = kids
    }

    onMapDataChanged: { computeWorld(); computeRings() }
    onFullChanged: { panOffset = Qt.point(0, 0); zoom = 1.0 }
    onHoveredIdChanged: links.requestPaint()

    function isNeighbor(a, b) {
        for (const e of mapData.edges) {
            if ((e.parent === a && e.child === b) || (e.parent === b && e.child === a)) return true
        }
        return false
    }

    component Note: Txt {
        width: parent.width; wrapMode: Text.Wrap; color: app.muted; size: 12
        lineHeight: 1.2; textFormat: Text.PlainText
    }

    Row {
        id: controlsRow
        spacing: 6
        width: parent.width
        height: 30
        Btn {
            objectName: "graphBack"; size: 12; text: "Back"; symbol: "arrow-left"
            anchors.verticalCenter: parent.verticalCenter
            enabled: graph.backStack.length > 0
            onClicked: graph.goBack()
        }
        Btn {
            objectName: "graphRootBtn"; size: 12; text: "Root"
            anchors.verticalCenter: parent.verticalCenter
            enabled: graph.selected !== "root"
            onClicked: graph.goRoot()
        }
        Btn {
            objectName: "graphToggleFull"; size: 12; symbol: graph.full ? "focus" : "expand"; iconSize: 14; gap: 5
            anchors.verticalCenter: parent.verticalCenter
            text: graph.full ? "Focus" : "Full graph"
            onClicked: graph.full = !graph.full
        }
        Btn {
            objectName: "graphZoomIn"; size: 12; symbol: "zoom-in"; iconSize: 15
            anchors.verticalCenter: parent.verticalCenter
            visible: graph.full
            tip: "Zoom in"
            onClicked: graph.zoom = Math.min(2.5, graph.zoom * 1.25)
        }
        Btn {
            objectName: "graphZoomOut"; size: 12; symbol: "zoom-out"; iconSize: 15
            anchors.verticalCenter: parent.verticalCenter
            visible: graph.full
            tip: "Zoom out"
            onClicked: graph.zoom = Math.max(0.4, graph.zoom / 1.25)
        }
        Btn {
            objectName: "graphFit"; size: 12; text: "Fit"
            visible: graph.full
            onClicked: { graph.zoom = 1.0; graph.panOffset = Qt.point(0, 0) }
        }
        Txt {
            anchors.verticalCenter: parent.verticalCenter
            elide: Text.ElideRight; textFormat: Text.PlainText
            width: Math.min(parent.width - 330, implicitWidth)
            text: (graph.nodeById[graph.selected] || {title: ""}).title
            weight: Font.DemiBold; size: 13
        }
    }

    Rectangle {
        objectName: "graphViewport"
        width: parent.width
        height: Math.max(200, graph.viewportHeight - controlsRow.height - graph.detailsH - 24)
        radius: 12; clip: true
        color: app.dark ? "#161D1A" : "#F4F6F1"
        border.color: app.line
        Canvas {
            id: paper
            anchors.fill: parent
            onPaint: {
                const ctx = getContext("2d")
                ctx.clearRect(0, 0, width, height)
                ctx.fillStyle = app.dark ? "#232E29" : "#DDE3DA"
                const step = 22
                for (let x = step / 2; x < width; x += step) {
                    for (let y = step / 2; y < height; y += step) {
                        ctx.beginPath()
                        ctx.arc(x, y, 0.8, 0, 2 * Math.PI)
                        ctx.fill()
                    }
                }
            }
            onWidthChanged: requestPaint()
            onHeightChanged: requestPaint()
        }
        Item {
            id: area
            anchors.fill: parent
            property var nodeItems: ({})

            Canvas {
                id: links
                anchors.fill: parent
                onPaint: {
                    const ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    for (const e of graph.mapData.edges) {
                        const a = area.nodeItems[e.parent], b = area.nodeItems[e.child]
                        if (!a || !b || !a.visible || !b.visible) continue
                        const fade = Math.min(a.opacity, b.opacity)
                        if (fade < 0.02) continue
                        const hoverHit = graph.hoveredId && (e.parent === graph.hoveredId || e.child === graph.hoveredId)
                        const outOfSelected = !graph.full && e.parent === graph.selected
                        const incident = !graph.full && (e.parent === graph.selected || e.child === graph.selected)
                        ctx.strokeStyle = outOfSelected ? app.green : app.dark ? "#55635C" : "#C0C8BC"
                        ctx.globalAlpha = outOfSelected ? 0.95 * fade
                            : incident ? (graph.full ? 0.5 : 0.75) * fade
                            : hoverHit ? 0.95 * fade
                            : (0.30 + 0.55 * fade) * fade
                        ctx.lineWidth = outOfSelected || hoverHit ? 1.8 : incident ? 1.5 : 1.2
                        ctx.beginPath()
                        ctx.moveTo(a.x + a.width / 2, a.y + a.height / 2)
                        ctx.lineTo(b.x + b.width / 2, b.y + b.height / 2)
                        ctx.stroke()
                    }
                    ctx.globalAlpha = 1.0
                }
            }

            Repeater {
                model: graph.mapData.nodes
                delegate: Rectangle {
                    id: nodeRect
                    required property var modelData
                    required property int index
                    objectName: "graphNode-" + modelData.id
                    property var w: graph.world[modelData.id] || {x: 0, y: 0}
                    readonly property bool isSelected: modelData.id === graph.selected
                    readonly property bool isChild: !!graph.childOfSelected[modelData.id]
                    readonly property bool isHovered: graph.hoveredId === modelData.id
                    readonly property bool isNeighborHovered: graph.hoveredId && !isHovered && graph.isNeighbor(modelData.id, graph.hoveredId)
                    readonly property bool dimmed: graph.hoveredId && !isHovered && !isNeighborHovered
                    readonly property int ring: graph.full ? 1 : (graph.rings[modelData.id] !== undefined ? graph.rings[modelData.id] : 3)
                    readonly property real baseOp: graph.full ? 1.0 : ring === 0 ? 1.0 : ring === 1 ? 1.0 : ring === 2 ? 0.55 : 0.0
                    readonly property real baseScale: ring === 2 && !graph.full ? 0.84 : 1
                    readonly property real labelSize: ring === 0 ? 13 : ring === 1 ? 11 : 10
                    visible: opacity > 0.01
                    width: Math.max(58, Math.min(nodeLabel.implicitWidth + 22, ring === 2 && !graph.full ? 150 : 190))
                    height: ring === 0 ? 34 : 30
                    radius: height / 2
                    scale: baseScale * (isHovered ? 1.09 : 1)
                    x: graph.cameraX + w.x * graph.viewScale - width / 2
                    y: graph.cameraY + w.y * graph.viewScale - height / 2
                    opacity: baseOp <= 0 ? 0 : (isHovered ? Math.max(baseOp, 0.95) : isNeighborHovered ? Math.max(baseOp, 0.85) : dimmed ? baseOp * 0.45 : baseOp)
                    color: isSelected ? app.green : isChild && !graph.full ? app.mint : app.surface
                    border.color: isHovered ? app.green : isSelected ? app.green : isChild && !graph.full ? app.green : app.line
                    border.width: isHovered ? 2 : 1
                    Behavior on opacity { NumberAnimation { duration: 300; easing.type: Easing.InOutCubic } }
                    Behavior on scale { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                    Behavior on border.width { NumberAnimation { duration: 150 } }
                    Component.onCompleted: area.nodeItems[modelData.id] = this
                    Component.onDestruction: delete area.nodeItems[modelData.id]
                    onXChanged: links.requestPaint()
                    onYChanged: links.requestPaint()
                    onOpacityChanged: links.requestPaint()
                    onVisibleChanged: links.requestPaint()
                    ToolTip.text: modelData.title
                    ToolTip.visible: isHovered && nodeLabel.truncated
                    ToolTip.delay: 350
                    // halo on hover
                    Rectangle {
                        visible: nodeRect.isHovered
                        anchors.centerIn: parent
                        width: parent.width + 10; height: parent.height + 10
                        radius: (parent.height + 10) / 2
                        color: "transparent"
                        border.color: app.green
                        border.width: 1
                        opacity: 0.35
                        z: -1
                    }
                    Txt {
                        id: nodeLabel
                        anchors.centerIn: parent
                        text: nodeRect.modelData.title
                        size: nodeRect.labelSize
                        textFormat: Text.PlainText
                        color: nodeRect.isSelected ? app.accentText : app.ink
                        width: Math.min(parent.width - 10, implicitWidth)
                        elide: Text.ElideRight
                        horizontalAlignment: Text.AlignHCenter
                    }
                    HoverHandler {
                        id: hover
                        enabled: nodeRect.baseOp > 0.3
                        acceptedDevices: PointerDevice.Mouse
                        cursorShape: Qt.PointingHandCursor
                        onHoveredChanged: {
                            if (hovered) graph.hoveredId = nodeRect.modelData.id
                            else if (graph.hoveredId === nodeRect.modelData.id) graph.hoveredId = ""
                        }
                    }
                    MouseArea {
                        anchors.fill: parent
                        objectName: "graphHit-" + nodeRect.modelData.id
                        enabled: nodeRect.baseOp > 0.3
                        preventStealing: !graph.full && nodeRect.isSelected
                        property bool sliding: false
                        property bool slideHandled: false
                        onPressed: {
                            sliding = nodeRect.isSelected && !graph.full
                            slideHandled = false
                        }
                        onClicked: {
                            if (slideHandled) {
                                slideHandled = false
                                return
                            }
                            if (graph.full) {
                                graph.focusNode(nodeRect.modelData.id)
                                graph.full = false
                            } else {
                                graph.focusNode(nodeRect.modelData.id)
                            }
                        }
                        onReleased: mouse => {
                            if (!sliding) return
                            sliding = false
                            if (graph.full || !nodeRect.isSelected) return
                            const pos = mapToItem(area, mouse.x, mouse.y)
                            let best = null, bestDist = 1e9
                            for (const id in area.nodeItems) {
                                const it = area.nodeItems[id]
                                if (!it || it === nodeRect || !it.modelData) continue
                                if (!(it.baseOp > 0.3) || !it.visible) continue
                                if (pos.x < it.x - 4 || pos.x > it.x + it.width + 4 ||
                                    pos.y < it.y - 4 || pos.y > it.y + it.height + 4) continue
                                const dx = pos.x - (it.x + it.width / 2), dy = pos.y - (it.y + it.height / 2)
                                const dist = dx * dx + dy * dy
                                if (dist < bestDist) { bestDist = dist; best = it }
                            }
                            if (best) {
                                slideHandled = true
                                graph.focusNode(best.modelData.id)
                            }
                        }
                    }
                }
            }
            MouseArea {
                anchors.fill: parent
                enabled: graph.full
                z: -1
                property point last: Qt.point(0, 0)
                onPressed: mouse => { last = Qt.point(mouse.x, mouse.y) }
                onPositionChanged: mouse => {
                    if (!pressed) return
                    graph.panOffset = Qt.point(graph.panOffset.x + mouse.x - last.x, graph.panOffset.y + mouse.y - last.y)
                    last = Qt.point(mouse.x, mouse.y)
                }
            }
        }
        Note {
            anchors.centerIn: parent
            visible: graph.mapData.nodes.length === 0
            text: "No memory graph yet."
            width: parent.width - 40
            horizontalAlignment: Text.AlignHCenter
        }
    }

    // ---- selected node details: a panel under the canvas ----
    property string editing: ""   // "", "add" or "edit"
    property string newKind: "note"
    property bool confirmDelete: false
    property string editError: ""
    property string editTitle: ""
    readonly property bool fixedNode: ["root", "pinned", "skills"].includes(selected) || selected.startsWith("pin:")
    function startEdit(mode) {
        editing = mode; editError = ""; confirmDelete = false
        editTitle = mode === "edit" ? (selectedNode.title || "") : ""
        titleField.text = editTitle
        bodyField.text = mode === "edit" ? (selectedNode.text || "") : ""
    }
    function saveEdit() {
        const op = editing === "add"
            ? {op: "create", id: "new1", parent: selected, kind: newKind, title: titleField.text.trim(), text: bodyField.text}
            : {op: "edit", id: selected, text: bodyField.text, original: selectedNode.text || ""}
        if (editing === "edit" && titleField.text.trim() !== editTitle) {
            op.title = titleField.text.trim()
            op.originalTitle = editTitle
        }
        editError = localChat.changeMemory(op)
        if (!editError) editing = ""
    }
    function deleteSelected() {
        if (!confirmDelete) { confirmDelete = true; return }
        editError = localChat.changeMemory({op: "delete", id: selected})
        confirmDelete = false
    }
    property real detailsH: Math.min(detailsPanel.implicitHeight, graph.viewportHeight * (editing ? 0.55 : 0.3))
    Flickable {
        width: parent.width
        height: graph.detailsH
        contentHeight: detailsPanel.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
    Column {
        id: detailsPanel
        width: parent.width; spacing: 6
        Row {
            spacing: 7
            TextEdit {
                objectName: "graphNodeTitle"
                width: Math.min(implicitWidth, graph.width - 130)
                text: graph.selectedNode.title || ""
                readOnly: true; selectByMouse: true
                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                font.family: app.sans; font.pixelSize: 14; font.weight: Font.DemiBold; color: app.ink
            }
            Txt {
                anchors.verticalCenter: parent.verticalCenter
                text: (graph.selectedNode.kind || "") + " · " + ((graph.selectedNode.children || []).length) + " inside"
                color: app.muted; size: 12
            }
        }
        Row {
            spacing: 6
            visible: !!graph.selectedNode.id && graph.editing === ""
            Btn {
                objectName: "graphAddChild"; text: "Add child"; symbol: "plus"
                size: 12; iconSize: 13; height: 28; outline: app.line
                visible: graph.selected !== "pinned" && !graph.selected.startsWith("pin:")
                onClicked: graph.startEdit("add")
            }
            Btn {
                objectName: "graphEdit"; text: "Edit"
                size: 12; height: 28; outline: app.line
                visible: !graph.fixedNode
                onClicked: graph.startEdit("edit")
            }
            Btn {
                objectName: "graphDelete"
                text: !graph.confirmDelete ? "Delete"
                    : (graph.selectedNode.children || []).length ? "Delete it and what's inside?" : "Click again to delete"
                size: 12; height: 28; outline: app.line; ink: graph.confirmDelete ? app.sine : app.ink
                visible: !graph.fixedNode
                onClicked: graph.deleteSelected()
            }
        }
        Column {
            width: parent.width; spacing: 6
            visible: graph.editing !== ""
            Row {
                spacing: 6
                visible: graph.editing === "add"
                Repeater {
                    model: ["folder", "note", "skill"]
                    Btn {
                        required property string modelData
                        text: modelData; size: 12; height: 28; outline: app.line
                        fill: graph.newKind === modelData ? app.mint : "transparent"
                        onClicked: graph.newKind = modelData
                    }
                }
            }
            TextField {
                id: titleField
                width: parent.width; height: 34; leftPadding: 10
                placeholderText: "Title"; placeholderTextColor: app.muted
                font.family: app.sans; font.pixelSize: 13; color: app.ink
                background: Rectangle { color: app.inset; border.color: titleField.activeFocus ? app.green : app.line; radius: 8 }
            }
            Rectangle {
                width: parent.width; height: bodyField.implicitHeight + 12; radius: 8
                color: app.inset; border.color: bodyField.activeFocus ? app.green : app.line
                TextArea {
                    id: bodyField
                    x: 6; y: 6; width: parent.width - 12
                    font.family: app.sans; font.pixelSize: 13; color: app.ink
                    wrapMode: TextEdit.Wrap; selectByMouse: true
                    placeholderText: graph.newKind === "skill" && graph.editing === "add" ? "Use when: …" : "Text"
                    placeholderTextColor: app.muted; background: null
                }
            }
            Row {
                spacing: 6
                Btn {
                    objectName: "graphSave"; text: "Save"; size: 12; height: 28
                    fill: app.green; ink: app.accentText; over: app.pressedGreen
                    enabled: titleField.text.trim().length > 0
                    onClicked: graph.saveEdit()
                }
                Btn { text: "Cancel"; size: 12; height: 28; outline: app.line; onClicked: graph.editing = "" }
            }
        }
        Txt {
            visible: !!graph.editError
            width: parent.width; wrapMode: Text.Wrap
            text: graph.editError; color: app.sine; size: 12
        }
        TextEdit {
            objectName: "graphNodeText"
            width: parent.width
            visible: graph.editing === "" && !!(graph.selectedNode.text || "").length
            text: graph.selectedNode.text || ""
            readOnly: true; selectByMouse: true
            wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
            font.family: app.sans; font.pixelSize: 12; color: app.ink
        }
    }
    }
}
