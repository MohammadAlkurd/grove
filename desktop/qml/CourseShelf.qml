import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Dialogs

// Course material shelf: per-chat temporary documents. Items live in the chat
// metadata (extra.shelf), never in memory, unless the learner explicitly links
// one through the normal review card. The model can read pages while the chat
// lasts; nothing here is permanent on its own.
FocusScope {
    id: shelf
    objectName: "courseShelf"
    property bool narrow: false          // true: render as a centered dialog
    property bool open: false
    property var attachHandler: null     // (item) => attach page payload to composer
    property string mode: "list"         // list | reader
    property var current: ({})           // item open in the reader
    property int page: 1
    property bool outlineOpen: false
    property var linkReview: null        // pending link-to-memory review rows
    property string linkError: ""
    property bool linkBusy: false
    property int rangeFrom: 1
    property int rangeTo: 1
    signal closeRequested()

    function items() {
        const extra = (app.chat && app.chat.extra) || {}
        return (extra.shelf || [])
    }
    function writeItems(next) {
        const extra = Object.assign({}, (app.chat && app.chat.extra) || {}, {shelf: next})
        app.updateChat({extra: extra})
        app.persistMeta(app.current)
    }
    function addEntry(entry) {
        if (!entry || !entry.path) return
        const list = items().slice()
        if (list.some(e => e.path === entry.path)) {
            // already on the shelf: just open it
            const existing = list.find(e => e.path === entry.path)
            openReader(existing)
            return
        }
        entry = Object.assign({id: "sh" + Date.now().toString(36) + Math.floor(Math.random() * 999)}, entry)
        list.push(entry)
        writeItems(list)
        openReader(entry)
    }
    function addPath(path) {
        // a library file: reference it directly, no copy
        const info = localChat.shelfInfo(path)
        if (info.error) { app.toast(info.error); return }
        addEntry(info)
    }
    function addUrl(url) {
        // an arbitrary disk file: copy into the library first, then reference
        pendingImport = true
        localChat.shelfImport([url])
    }
    property bool pendingImport: false
    // tool-created files arrive live from the bridge: they join the panel as
    // temporary items without yanking the learner into the reader
    function addTempEntry(entry) {
        if (!entry || !entry.path) return
        const list = items().slice()
        if (list.some(e => e.path === entry.path)) return
        entry = Object.assign({id: "sh" + Date.now().toString(36) + Math.floor(Math.random() * 999)},
                              entry, {temporary: true})
        list.push(entry)
        writeItems(list)
    }
    Connections {
        target: typeof localChat !== "undefined" ? localChat : null
        function onTempFileCreated(info) { shelf.addTempEntry(info) }
    }
    function saveTemp(entry) {
        if (localChat.saveTempToLibrary(entry.path)) {
            const list = items().slice()
            const idx = list.findIndex(e => e.id === entry.id)
            if (idx >= 0) {
                list[idx] = Object.assign({}, list[idx], {saved: true})
                writeItems(list)
            }
            app.toast("Saved to Library.")
        } else {
            app.toast("Could not save that file.")
        }
    }
    function discardTemp(entry) {
        // one click, no confirmation — the file was never precious
        localChat.discardTempFile(entry.path)
        removeItem(entry.id)
    }
    property string downloadPath: ""
    FileDialog {
        id: downloader
        title: "Download"
        fileMode: FileDialog.SaveFile
        onAccepted: {
            if (!localChat.downloadFile(shelf.downloadPath, selectedFile))
                app.toast("Could not download the file")
            else app.toast("Downloaded")
        }
    }
    function downloadTemp(entry) {
        shelf.downloadPath = entry.path
        downloader.currentFile = (entry.title || "download") +
            (entry.kind === "image" ? ".png" : ".pdf")
        downloader.defaultSuffix = entry.kind === "image" ? "png" : "pdf"
        downloader.nameFilters = entry.kind === "image" ? ["PNG images (*.png)"] : ["PDF files (*.pdf)"]
        downloader.open()
    }
    function removeItem(id) {
        writeItems(items().filter(e => e.id !== id))
        if (current.id === id) backToList()
    }
    property var pdfAspects: []
    property real zoom: 1.0
    property real imgZoom: 1.0
    property bool imgError: false
    // settledZoom trails live zoom by the debounce timer: pages re-render at
    // the settled scale only, so a zoom gesture never triggers a render storm
    property real settledZoom: 1.0
    property real pinchStartZoom: 1.0
    function zoomAt(newZoom, fx, fy) {
        // zoom around the point (fx, fy) in flickable viewport coordinates
        if (pdfFlick) pdfFlick.cancelFlick()  // a ctrl+wheel must never scroll too
        newZoom = Math.max(0.25, Math.min(5.0, newZoom))
        if (Math.abs(newZoom - zoom) < 0.0005 || pdfAspects.length === 0) return
        const ratio = newZoom / zoom
        zoom = newZoom
        Qt.callLater(() => {
            // capture inside the deferred pass: the flickable applies its own
            // wheel scroll after the handler runs, and reading contentX/Y here
            // makes the anchor math absorb that scroll instead of adding to it
            const cx = pdfFlick.contentX, cy = pdfFlick.contentY
            pdfFlick.contentX = Math.max(0, (cx + fx) * ratio - fx)
            pdfFlick.contentY = Math.max(0, (cy + fy) * ratio - fy)
        })
        zoomDebounce.restart()
    }
    function fitPage() {
        // whole page height inside the viewport, using the first page's aspect
        if (!pdfAspects.length) return
        const z = Math.max(0.25, Math.min(5.0, (pdfFlick.height * pdfAspects[0]) / Math.max(40, pdfFlick.width)))
        zoomAt(z, pdfFlick.width / 2, pdfFlick.height / 2)
    }
    Shortcut {
        sequences: ["Ctrl+=", "Ctrl++"]
        enabled: shelf.visible && current && current.kind === "pdf"
        onActivated: shelf.zoomAt(shelf.zoom * 1.15, pdfFlick.width / 2, pdfFlick.height / 2)
    }
    Shortcut {
        sequence: "Ctrl+-"
        enabled: shelf.visible && current && current.kind === "pdf"
        onActivated: shelf.zoomAt(shelf.zoom / 1.15, pdfFlick.width / 2, pdfFlick.height / 2)
    }
    Shortcut {
        sequence: "Ctrl+0"
        enabled: shelf.visible && current && current.kind === "pdf"
        onActivated: shelf.zoomAt(1.0, pdfFlick.width / 2, pdfFlick.height / 2)
    }
    function openReader(item) {
        current = item
        page = Math.max(1, Math.min(item.count || 1, 1))
        rangeFrom = 1; rangeTo = 1
        linkReview = null; linkError = ""
        linkDescribing = false
        linkAlready = null
        outlineOpen = false
        zoom = 1.0
        settledZoom = 1.0
        imgZoom = 1.0
        imgError = false
        if (item.kind === "pdf") {
            const shape = localChat.pdfShape("file://" + item.path)
            pdfAspects = shape.aspects || []
        } else {
            pdfAspects = []
        }
        mode = "reader"
        // a fresh document always starts at the top: the flickable keeps its
        // scroll offset across openings otherwise
        Qt.callLater(() => { if (mode === "reader") pdfFlick.contentY = 0 })
    }
    function pageY(index) {
        // cumulative y of a 0-based page inside the continuous viewer
        const width = viewerCol.width
        let y = 0
        for (let i = 0; i < index && i < pdfAspects.length; i++)
            y += width / pdfAspects[i] + 10
        return y
    }
    function pageAt(yPos) {
        const width = viewerCol.width
        let y = 0
        for (let i = 0; i < pdfAspects.length; i++) {
            const h = width / pdfAspects[i] + 10
            if (yPos < y + h) return i + 1
            y += h
        }
        return Math.max(1, pdfAspects.length)
    }
    function jumpToPage(n) {
        n = Math.max(1, Math.min(current.count || 1, n))
        if (current.kind === "text") { page = n; return }
        page = n
        pdfFlick.contentY = pageY(n - 1)
    }
    // the list rows show a 'Last viewed p.N' hint: the reading position is
    // stamped onto the entry (per-chat metadata, like everything shelf)
    function stampViewed() {
        if (!current.id || !page) return
        const list = items().slice()
        const at = list.findIndex(e => e.id === current.id)
        if (at < 0 || list[at].lastPage === page) return
        list[at] = Object.assign({}, list[at], {lastPage: page})
        writeItems(list)
    }
    function backToList() {
        mode = "list"
        linkReview = null; linkError = ""
    }
    property var pageDataCache: ({})
    function pageData() {
        return pageDataCache
    }
    function refreshPage() {
        if (mode !== "reader" || !current.path) { pageDataCache = ({}); return }
        if (current.kind !== "text") { pageDataCache = ({}); return }
        pageDataCache = localChat.bookPage("file://" + current.path, page, false)
    }
    onPageChanged: { refreshPage(); stampViewed() }
    onCurrentChanged: refreshPage()
    onModeChanged: refreshPage()
    function sendPages(from, to) {
        if (!current.path) return
        const visual = current.kind !== "text"
        let sent = 0
        for (let p = from; p <= to; p++) {
            const result = localChat.bookPage("file://" + current.path, p, visual)
            if (result.error) { app.toast(result.error); continue }
            const item = { url: "file://" + current.path, text: result.text || "",
                           name: (current.title || "document") + " - page " + result.page }
            if (result.png) item.png = result.png
            if (attachHandler) attachHandler(item)
            sent++
        }
        if (sent) app.toast(sent === 1 ? "Page sent to the composer." : sent + " pages sent to the composer.")
    }
    property bool linkDescribing: false
    property bool linkFallback: false
    property string linkTitle: ""
    property var linkAlready: null   // same book already linked: dedupe card
    function linkHere() {
        linkError = ""
        linkFallback = false
        linkAlready = null
        // no title is typed in this UI, so "" lets the model name the note;
        // a typed title would win over the model's
        const result = localChat.planBookLink("file://" + current.path, "root",
                                              "", "", page, false,
                                              app.modelSettings.provider, app.modelSettings.model,
                                              app.modelSettings.vision)
        if (result.error) { linkError = result.error; return }
        if (result.already) {
            linkAlready = result.already
            return
        }
        if (result.pending) {
            // one bounded model call reads sample pages and writes the
            // description; the review rows arrive through bookLinkPlanned
            linkDescribing = true
            linkReview = []
            return
        }
        linkFallback = !!result.fallback
        linkTitle = result.title || ""
        linkReview = result.review || []
    }
    function linkAnotherPage() {
        linkError = ""
        const result = localChat.planBookLinkAnother()
        if (result.error) { linkError = result.error; return }
        linkAlready = null
        linkFallback = false
        linkTitle = result.title || ""
        linkReview = result.review || []
    }
    function openLinkedNote() {
        linkAlready = null
        app.openMemory()
    }
    function applyLink() {
        linkBusy = true
        const out = localChat.applyBookLink()
        if (out.error) { linkError = out.error; linkBusy = true }
    }
    Connections {
        target: typeof localChat !== "undefined" ? localChat : null
        function onShelfImported(result) {
            if (!shelf.pendingImport) return
            shelf.pendingImport = false
            for (const err of (result.errors || [])) app.toast(err)
            const entries = result.items || []
            if (entries.length) {
                for (let i = 0; i < entries.length - 1; i++) shelf.addEntry(entries[i])
                shelf.addEntry(entries[entries.length - 1])  // last one opens the reader
            }
        }
        function onBookLinkPlanned(result) {
            if (!shelf.linkDescribing) return
            shelf.linkDescribing = false
            if (result.error) { shelf.linkError = result.error; return }
            shelf.linkFallback = !!result.fallback
            shelf.linkTitle = result.title || ""
            shelf.linkReview = result.review || []
        }
        function onBookLinkDone(result) {
            shelf.linkBusy = false
            if (result.ok) {
                shelf.linkReview = null
                app.toast("Linked to memory. Review it in the Memory page.")
            } else if (result.error) {
                shelf.linkError = result.error
            }
        }
    }
    FileDialog {
        id: shelfPicker
        title: "Add course material"
        fileMode: FileDialog.OpenFiles
        nameFilters: ["Documents (*.pdf *.txt *.md)"]
        onAccepted: {
            shelf.pendingImport = true
            localChat.shelfImport(selectedFiles)
        }
    }
    function pickFiles() { shelfPicker.open() }
    function courseOn() {
        if (!app.live || typeof localChat === "undefined" || !localChat.courseMemory) return false
        return !!localChat.courseEnabledFor(app.current, app.modelSettings.provider, app.modelSettings.model)
    }
    function enableCourse() {
        if (typeof localChat === "undefined") return
        localChat.setCourseEnabled(app.current, true, app.modelSettings.provider, app.modelSettings.model)
        courseProbe.start()
    }
    // enabled state is not a property binding — probe lightly after toggles
    property bool courseOnNow: false
    function refreshCourseOn() { courseOnNow = courseOn() }
    Timer {
        id: courseProbe
        interval: 300; repeat: false
        onTriggered: shelf.refreshCourseOn()
    }
    Component.onCompleted: refreshCourseOn()

    // 'From library' inline list: library PDFs/text files, one click adds
    property bool libraryOpen: false
    property var libraryChoices: []
    property bool libraryHadAny: false
    function toggleLibrary() {
        libraryOpen = !libraryOpen
        if (libraryOpen) {
            const all = (typeof localChat !== "undefined" ? localChat.libraryItems() : []) || []
            const onShelf = items().map(e => e.path)
            const bookish = all.filter(e => e.kind === "PDFs" || e.kind === "Text" || e.kind === "Created")
            libraryHadAny = bookish.length > 0
            libraryChoices = bookish.filter(e => !onShelf.includes(e.path))
        }
    }

    // drag-over highlight state for the drop-zone card
    property bool dragHover: false
    property bool rangeOpen: false

    // ---------- presentation ----------
    Rectangle {
        anchors.fill: parent
        visible: shelf.narrow
        color: app.dark ? "#99060908" : "#50203229"
        MouseArea { anchors.fill: parent; onClicked: shelf.closeRequested() }
    }
    Rectangle {
        id: card
        objectName: "shelfCard"
        anchors {
            fill: parent
            margins: shelf.narrow ? 24 : 0
        }
        color: app.surface
        border.color: app.line
        radius: shelf.narrow ? 16 : 0
        clip: true

        ColumnLayout {
            anchors { fill: parent; margins: 14 }
            spacing: 10

            // ---------- one tidy top bar ----------
            RowLayout {
                Layout.fillWidth: true; spacing: 5
                Btn {
                    objectName: "shelfBack"
                    visible: shelf.mode === "reader"
                    symbol: "arrow-left"; iconSize: 14; ink: app.muted; width: 26; height: 26
                    tip: "Back to the list"
                    onClicked: shelf.backToList()
                }
                Txt {
                    text: shelf.mode === "reader" ? (shelf.current.title || "Course material")
                                                  : "Course material" + (shelf.items().length ? " · " + shelf.items().length : "")
                    size: 14; weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight
                }
                // reader-only: page position, zoom, fit, outline — compact and tidy
                Row {
                    visible: shelf.mode === "reader"
                    spacing: 3
                    TextField {
                        id: pageField
                        objectName: "shelfPageField"
                        text: shelf.page.toString()
                        validator: IntValidator { bottom: 1; top: Math.max(1, shelf.current.count || 1) }
                        font.family: app.sans; font.pixelSize: 11
                        implicitWidth: 36; implicitHeight: 26; horizontalAlignment: Text.AlignHCenter
                        padding: 2
                        onAccepted: shelf.jumpToPage(parseInt(text) || 1)
                    }
                    Txt {
                        text: "/ " + (shelf.current.count || 0); size: 11; color: app.muted
                        anchors.verticalCenter: parent.verticalCenter
                    }
                }
                Btn {
                    objectName: "shelfZoomOut"
                    visible: shelf.mode === "reader" && shelf.current.kind !== "text" && shelf.pdfAspects.length > 0
                    text: "\u2212"; size: 13; ink: app.muted; width: 22; height: 24
                    tip: "Zoom out"
                    enabled: shelf.zoom > 0.25
                    onClicked: shelf.zoomAt(shelf.zoom / 1.25, pdfFlick.width / 2, pdfFlick.height / 2)
                }
                Txt {
                    objectName: "shelfZoomLabel"
                    visible: shelf.mode === "reader" && shelf.current.kind !== "text" && shelf.pdfAspects.length > 0
                    text: Math.round(shelf.zoom * 100) + "%"; size: 10; color: app.muted
                }
                Btn {
                    objectName: "shelfZoomIn"
                    visible: shelf.mode === "reader" && shelf.current.kind !== "text" && shelf.pdfAspects.length > 0
                    text: "+"; size: 13; ink: app.muted; width: 22; height: 24
                    tip: "Zoom in"
                    enabled: shelf.zoom < 5.0
                    onClicked: shelf.zoomAt(shelf.zoom * 1.25, pdfFlick.width / 2, pdfFlick.height / 2)
                }
                Btn {
                    objectName: "shelfZoomFitWidth"
                    visible: shelf.mode === "reader" && shelf.current.kind !== "text" && shelf.pdfAspects.length > 0
                    text: "Fit"; size: 10; ink: app.muted; width: 26; height: 24
                    tip: "Fit page width"
                    onClicked: shelf.zoomAt(1.0, pdfFlick.width / 2, pdfFlick.height / 2)
                }
                Btn {
                    objectName: "shelfZoomFitPage"
                    visible: shelf.mode === "reader" && shelf.current.kind !== "text" && shelf.pdfAspects.length > 0
                    symbol: "file-text"; iconSize: 12; ink: app.muted; width: 24; height: 24
                    tip: "Fit whole page"
                    onClicked: shelf.fitPage()
                }
                Btn {
                    objectName: "shelfOutlineToggle"
                    visible: shelf.mode === "reader" && (shelf.current.outline || []).length > 0
                    symbol: "book-open"; iconSize: 13; ink: app.muted; width: 24; height: 24
                    tip: "Outline"
                    onClicked: shelf.outlineOpen = !shelf.outlineOpen
                }
                Btn {
                    objectName: "shelfClose"
                    symbol: "x"; iconSize: 14; ink: app.muted; width: 26; height: 26; tip: "Close course material"
                    onClicked: shelf.closeRequested()
                }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: app.line }

            // ---------- list mode ----------
            ColumnLayout {
                visible: shelf.mode === "list"
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 10

                // dashed drop-zone card: the single obvious way to add material
                Rectangle {
                    objectName: "shelfDropZone"
                    Layout.fillWidth: true
                    height: shelf.items().length === 0 ? 120 : 84
                    radius: 12
                    color: shelf.dragHover ? app.hover : app.inset
                    border.color: "transparent"
                    Canvas {
                        anchors.fill: parent
                        onPaint: {
                            const ctx = getContext("2d")
                            ctx.reset()
                            ctx.setLineDash([5, 4])
                            ctx.strokeStyle = shelf.dragHover ? app.green : app.line
                            ctx.lineWidth = shelf.dragHover ? 2 : 1.4
                            const r = 12, x = 1, y = 1, w = width - 2, h = height - 2
                            ctx.beginPath()
                            ctx.moveTo(x + r, y)
                            ctx.lineTo(x + w - r, y)
                            ctx.arcTo(x + w, y, x + w, y + r, r)
                            ctx.lineTo(x + w, y + h - r)
                            ctx.arcTo(x + w, y + h, x + w - r, y + h, r)
                            ctx.lineTo(x + r, y + h)
                            ctx.arcTo(x, y + h, x, y + h - r, r)
                            ctx.lineTo(x, y + r)
                            ctx.arcTo(x, y, x + r, y, r)
                            ctx.closePath()
                            ctx.stroke()
                        }
                        onWidthChanged: requestPaint()
                        onHeightChanged: requestPaint()
                        Connections {
                            target: shelf
                            function onDragHoverChanged() { dashCanvas.requestPaint() }
                        }
                        id: dashCanvas
                    }
                    Column {
                        anchors.centerIn: parent
                        spacing: 8
                        Txt {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: shelf.dragHover ? "Drop to add" : "Drop PDFs or text files, or choose files"
                            size: 12; color: app.muted
                        }
                        Row {
                            anchors.horizontalCenter: parent.horizontalCenter
                            spacing: 8
                            Btn {
                                objectName: "shelfAdd"
                                text: "Add files"; symbol: "plus"; size: 12; height: 30
                                ink: app.accentText; fill: app.green; over: app.pressedGreen
                                tip: "Add a PDF or text file from disk"
                                onClicked: shelf.pickFiles()
                            }
                            Btn {
                                objectName: "shelfLibraryToggle"
                                text: "From library"; size: 12; height: 30; ink: app.ink; outline: app.line
                                tip: "Add a file already in the Library"
                                onClicked: shelf.toggleLibrary()
                            }
                        }
                    }
                }

                // course-memory notice: the model can only read shelf material when it is on
                Rectangle {
                    visible: !shelf.courseOnNow
                    Layout.fillWidth: true
                    height: noticeRow.height + 16
                    radius: 10
                    color: app.inset
                    border.color: app.line
                    Row {
                        id: noticeRow
                        anchors { centerIn: parent; left: parent.left; leftMargin: 10 }
                        width: parent.width - 20
                        spacing: 8
                        Txt {
                            objectName: "shelfCourseNotice"
                            text: "Turn on Course memory so Grove can read these."
                            size: 12; color: app.muted; width: parent.width - 100
                            wrapMode: Text.Wrap; anchors.verticalCenter: parent.verticalCenter
                        }
                        Btn {
                            objectName: "shelfCourseEnable"
                            text: "Turn on"; size: 12; height: 28; ink: app.green
                            anchors.verticalCenter: parent.verticalCenter
                            onClicked: shelf.enableCourse()
                        }
                    }
                }

                // inline 'From library' chooser: one click adds
                Rectangle {
                    visible: shelf.libraryOpen
                    Layout.fillWidth: true
                    height: Math.min(libraryCol.height + 12, 200)
                    radius: 10
                    color: app.surface
                    border.color: app.line
                    clip: true
                    Flickable {
                        anchors { fill: parent; margins: 6 }
                        contentHeight: libraryCol.height
                        clip: true; boundsBehavior: Flickable.StopAtBounds
                        Column {
                            id: libraryCol
                            width: parent.width
                            spacing: 2
                            Txt {
                                visible: shelf.libraryChoices.length === 0
                                text: shelf.libraryHadAny ? "Everything bookish is already here." : "No PDFs or text files in the Library yet."
                                size: 12; color: app.muted; bottomPadding: 4
                            }
                            Repeater {
                                model: shelf.libraryOpen ? shelf.libraryChoices : []
                                delegate: Rectangle {
                                    id: libRow
                                    required property var modelData
                                    width: libraryCol.width; height: 34; radius: 8
                                    color: libHover.hovered ? app.hover : "transparent"
                                    HoverHandler { id: libHover }
                                    Row {
                                        anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                                        spacing: 8
                                        Glyph {
                                            name: libRow.modelData.kind === "PDFs" || libRow.modelData.kind === "Created" ? "book-open" : "file-text"
                                            tint: app.muted; anchors.verticalCenter: parent.verticalCenter
                                        }
                                        Txt {
                                            text: libRow.modelData.name; size: 12
                                            width: parent.width - 60; elide: Text.ElideRight
                                            anchors.verticalCenter: parent.verticalCenter
                                        }
                                        Btn {
                                            objectName: "shelfLibraryAdd"
                                            symbol: "plus"; iconSize: 13; ink: app.green; width: 26; height: 26
                                            anchors.verticalCenter: parent.verticalCenter
                                            tip: "Add to course material"
                                            onClicked: {
                                                shelf.addPath(libRow.modelData.path)
                                                shelf.libraryOpen = false
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // empty state: centered, quiet
                Column {
                    visible: shelf.items().length === 0
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 8
                    Item { Layout.fillWidth: false; height: 30 }
                    Glyph { name: "book-open"; size: 30; tint: app.muted; anchors.horizontalCenter: parent.horizontalCenter }
                    Txt {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "Temporary books and notes for this chat."
                        size: 13; color: app.muted
                    }
                }

                // item cards
                Flickable {
                    visible: shelf.items().length > 0
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    contentHeight: itemCol.height
                    clip: true; boundsBehavior: Flickable.StopAtBounds
                    Column {
                        id: itemCol
                        width: parent.width
                        spacing: 6
                        Repeater {
                            model: shelf.items()
                            delegate: Rectangle {
                                id: shelfRow
                                required property var modelData
                                required property int index
                                width: itemCol.width; height: 56; radius: 10
                                color: rowHover.hovered ? app.hover : app.inset
                                border.color: app.line
                                // HoverHandler is not stolen by the action buttons' MouseAreas,
                                // so the actions never flicker while moving onto them
                                HoverHandler { id: rowHover }
                                Row {
                                    anchors { fill: parent; leftMargin: 10; rightMargin: 10 }
                                    spacing: 10
                                    Rectangle {
                                        width: 38; height: 38; radius: 8
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: app.dark ? "#23362C" : "#E3EEE5"
                                        Glyph {
                                            anchors.centerIn: parent
                                            name: shelfRow.modelData.kind === "text" ? "file-text"
                                                  : shelfRow.modelData.kind === "image" ? "scan-text" : "book-open"
                                            size: 18; tint: app.green
                                        }
                                    }
                                    Column {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: parent.width - 38 - actions.width - 34
                                        spacing: 2
                                        Txt {
                                            width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                                            text: shelfRow.modelData.title || "document"; size: 13; weight: Font.DemiBold
                                        }
                                        Txt {
                                            textFormat: Text.PlainText
                                            property bool missing: !!shelfRow.modelData.temporary
                                                && (typeof localChat !== "undefined") && !localChat.tempFileExists(shelfRow.modelData.path)
                                            text: missing ? "File missing"
                                                  : (shelfRow.modelData.kind === "text" ? "Text"
                                                     : shelfRow.modelData.kind === "image" ? "Image" : "PDF")
                                                  + (shelfRow.modelData.kind === "image" ? "" : " · " + (shelfRow.modelData.count || 0) + " pages")
                                                  + (shelfRow.modelData.temporary ? (shelfRow.modelData.saved ? " · Saved" : " · Temporary") : "")
                                                  + (shelfRow.modelData.lastPage ? " · Last viewed p." + shelfRow.modelData.lastPage : "")
                                            size: 11
                                            color: missing ? app.sine : app.muted
                                        }
                                    }
                                    Row {
                                        id: actions
                                        // reserved per visible button: the meta column never jumps on hover
                                        width: shelfRow.modelData.temporary ? 112 : 86
                                        anchors.verticalCenter: parent.verticalCenter
                                        spacing: 2
                                        visible: rowHover.hovered
                                        Btn {
                                            objectName: "shelfItemOpen"
                                            symbol: "chevron-right"; iconSize: 14; ink: app.muted; width: 26; height: 28
                                            tip: "Open"
                                            onClicked: shelf.openReader(shelfRow.modelData)
                                        }
                                        Btn {
                                            objectName: "shelfItemSaveToLibrary"
                                            visible: !!shelfRow.modelData.temporary && !shelfRow.modelData.saved
                                            symbol: "archive"; iconSize: 13; ink: app.green; width: 26; height: 28
                                            tip: "Save to Library"
                                            onClicked: shelf.saveTemp(shelfRow.modelData)
                                        }
                                        Btn {
                                            objectName: "shelfItemDownload"
                                            visible: !!shelfRow.modelData.temporary
                                            symbol: "download"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                            tip: "Download"
                                            onClicked: shelf.downloadTemp(shelfRow.modelData)
                                        }
                                        Btn {
                                            objectName: "shelfItemDiscard"
                                            visible: !!shelfRow.modelData.temporary
                                            symbol: "trash-2"; iconSize: 13; ink: app.sine; width: 26; height: 28
                                            tip: "Discard"
                                            onClicked: shelf.discardTemp(shelfRow.modelData)
                                        }
                                        Btn {
                                            objectName: "shelfItemSave"
                                            visible: !shelfRow.modelData.temporary
                                            symbol: "bookmark"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                            tip: "Link to memory"
                                            onClicked: {
                                                shelf.openReader(shelfRow.modelData)
                                                shelf.linkHere()
                                            }
                                        }
                                        Btn {
                                            objectName: "shelfItemRemove"
                                            visible: !shelfRow.modelData.temporary
                                            symbol: "x"; iconSize: 13; ink: app.muted; width: 26; height: 28
                                            tip: "Remove from course material"
                                            onClicked: shelf.removeItem(shelfRow.modelData.id)
                                        }
                                    }
                                }
                                // the subtle capability tag: only while course memory can actually read
                                Txt {
                                    visible: shelf.courseOnNow
                                    anchors { right: parent.right; top: parent.top; rightMargin: 8; topMargin: 4 }
                                    text: "Model can read this"
                                    size: 9; color: app.green
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    onClicked: shelf.openReader(shelfRow.modelData)
                                }
                            }
                        }
                    }
                }
            }

            // ---------- reader mode ----------
            ColumnLayout {
                visible: shelf.mode === "reader"
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 8
                // outline list
                Column {
                    visible: shelf.outlineOpen
                    Layout.fillWidth: true; spacing: 2
                    Repeater {
                        model: shelf.outlineOpen ? (shelf.current.outline || []) : []
                        delegate: Rectangle {
                            required property var modelData
                            width: parent.width; height: 24; radius: 6
                            color: outHover.hovered ? app.hover : "transparent"
                            HoverHandler { id: outHover }
                            Row {
                                anchors { verticalCenter: parent.verticalCenter; left: parent.left; leftMargin: 6 }
                                spacing: 6
                                Txt { text: modelData.title; size: 11; width: 200; elide: Text.ElideRight }
                                Txt { text: "p" + modelData.page; size: 11; color: app.muted }
                            }
                            MouseArea { anchors.fill: parent; onClicked: { shelf.jumpToPage(modelData.page); shelf.outlineOpen = false } }
                        }
                    }
                }
                Txt {
                    visible: shelf.linkDescribing
                    Layout.fillWidth: true; wrapMode: Text.Wrap; size: 12; color: app.muted
                    text: "Reading the book to describe it…"
                }
                // already-linked card: the same book is never described or
                // duplicated silently — open the existing note or link another
                // start page reusing its title and description
                Column {
                    visible: !!shelf.linkAlready
                    Layout.fillWidth: true; spacing: 6
                    Rectangle { width: parent.width; height: 1; color: app.edge }
                    Txt {
                        width: parent.width; wrapMode: Text.Wrap; size: 12; weight: Font.DemiBold
                        text: "Already linked as \u201c" + ((shelf.linkAlready || {}).title || "") + "\u201d"
                    }
                    Row {
                        spacing: 8
                        Btn {
                            objectName: "shelfLinkOpenExisting"
                            text: "Open that note"; size: 12
                            ink: app.accentText; fill: app.green; over: app.pressedGreen
                            onClicked: shelf.openLinkedNote()
                        }
                        Btn {
                            objectName: "shelfLinkAnotherPage"
                            visible: !(shelf.linkAlready || {}).samePage
                            text: "Link another start page"; size: 12; ink: app.muted
                            onClicked: { shelf.linkAlready = null; shelf.linkAnotherPage() }
                        }
                    }
                }
                // inline review card
                Column {
                    visible: !!shelf.linkReview && (shelf.linkReview || []).length > 0
                    Layout.fillWidth: true; spacing: 6
                    Rectangle { width: parent.width; height: 1; color: app.edge }
                    Txt { text: "Save to memory?"; size: 13; weight: Font.DemiBold }
                    Txt {
                        visible: !!shelf.linkTitle
                        width: parent.width; wrapMode: Text.Wrap; size: 12; weight: Font.DemiBold
                        text: shelf.linkTitle
                    }
                    Repeater {
                        model: shelf.linkReview || []
                        delegate: Txt {
                            required property var modelData
                            width: parent.width; wrapMode: Text.Wrap; size: 11; color: app.muted
                            text: (modelData.after || "").slice(0, 900)
                        }
                    }
                    Txt {
                        visible: shelf.linkFallback
                        width: parent.width; wrapMode: Text.Wrap; size: 11; color: app.muted
                        text: "Couldn't summarize the book — the note uses the file name and outline."
                    }
                    Txt {
                        visible: !!shelf.linkError; color: "#CD5C5C"; size: 11
                        width: parent.width; wrapMode: Text.Wrap; text: shelf.linkError
                    }
                    Row {
                        spacing: 8
                        Btn {
                            objectName: "shelfLinkApply"
                            text: shelf.linkBusy ? "Applying…" : "Apply"; size: 12
                            ink: app.accentText; fill: app.green; over: app.pressedGreen
                            enabled: !shelf.linkBusy
                            onClicked: shelf.applyLink()
                        }
                        Btn {
                            objectName: "shelfLinkDiscard"
                            text: "Discard"; size: 12; ink: app.muted
                            onClicked: { shelf.linkReview = null; shelf.linkAlready = null; localChat.cancelBookLink() }
                        }
                    }
                }
                // ---------- viewer ----------
                // PDFs: continuous-scroll rendered pages, zoomable, lazy. Text
                // files keep their plain single-page text view — that IS their content.
                // image viewer: fit by default, ctrl+wheel zooms around the cursor
                Rectangle {
                    visible: shelf.mode === "reader" && shelf.current.kind === "image"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    color: app.inset; radius: 10; border.color: app.line; clip: true
                    Flickable {
                        id: imgFlick
                        anchors { fill: parent; margins: 6 }
                        contentWidth: imgItem.width * shelf.imgZoom
                        contentHeight: imgItem.height * shelf.imgZoom
                        clip: true; boundsBehavior: Flickable.StopAtBounds
                        WheelHandler {
                            acceptedModifiers: Qt.ControlModifier
                            onWheel: event => {
                                const dy = event.angleDelta.y !== 0 ? event.angleDelta.y : event.pixelDelta.y * 4
                                if (dy === 0) { event.accepted = true; return }
                                const factor = dy > 0 ? 1.15 : 1 / 1.15
                                const oldZ = shelf.imgZoom
                                const newZ = Math.max(0.25, Math.min(5.0, oldZ * factor))
                                if (newZ === oldZ) { event.accepted = true; return }
                                // zoom around the cursor: handler events arrive in
                                // content coordinates (the flickable reparents its
                                // children), so viewport position = event - contentX/Y
                                const vx = event.x - imgFlick.contentX
                                const vy = event.y - imgFlick.contentY
                                const ix = event.x / oldZ
                                const iy = event.y / oldZ
                                shelf.imgZoom = newZ
                                imgFlick.contentX = ix * newZ - vx
                                imgFlick.contentY = iy * newZ - vy
                                event.accepted = true
                            }
                        }
                        Image {
                            id: imgItem
                            objectName: "shelfImageView"
                            source: shelf.current.kind === "image" ? "file://" + shelf.current.path : ""
                            fillMode: Image.PreserveAspectFit
                            width: shelf.current.kind === "image" ? Math.max(imgFlick.width, implicitWidth) : 0
                            height: shelf.current.kind === "image" ? Math.max(imgFlick.height, implicitHeight) : 0
                            scale: shelf.imgZoom
                            transformOrigin: Item.TopLeft
                            smooth: true
                            cache: false
                            onStatusChanged: if (status === Image.Error) shelf.imgError = true
                        }
                    }
                    Txt {
                        visible: shelf.imgError
                        anchors.centerIn: parent
                        text: "File missing"
                        size: 13; color: app.sine
                    }
                }
                Rectangle {
                    visible: shelf.current.kind !== "text" && shelf.current.kind !== "image"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    color: app.inset; radius: 10; border.color: app.line; clip: true
                    Timer {
                        id: zoomDebounce
                        interval: 150
                        onTriggered: shelf.settledZoom = shelf.zoom
                    }
                    Flickable {
                        id: pdfFlick
                        objectName: "shelfPdfView"
                        anchors { fill: parent; margins: 6 }
                        contentWidth: viewerCol.width
                        contentHeight: viewerCol.height
                        clip: true
                        boundsBehavior: Flickable.StopAtBounds
                        flickableDirection: shelf.zoom > 1.001 ? Flickable.HorizontalAndVerticalFlick : Flickable.VerticalFlick
                        WheelHandler {
                            // plain wheel: scroll manually and always accept. The
                            // flickable must never see the event (it would double
                            // scroll), and trackpads report pixel-only deltas that
                            // the flickable does not handle at all
                            acceptedModifiers: Qt.NoModifier
                            onWheel: event => {
                                const dy = event.angleDelta.y !== 0 ? event.angleDelta.y * 0.4 : event.pixelDelta.y
                                if (dy === 0) { event.accepted = true; return }
                                const maxY = Math.max(0, pdfFlick.contentHeight - pdfFlick.height)
                                pdfFlick.contentY = Math.max(0, Math.min(maxY, pdfFlick.contentY - dy))
                                event.accepted = true
                            }
                        }
                        PinchHandler {
                            target: null
                            grabPermissions: PointerHandler.TakeOverForbidden
                            onActiveChanged: if (active) shelf.pinchStartZoom = shelf.zoom
                            onActiveScaleChanged: {
                                if (activeScale > 0.05)
                                    shelf.zoomAt(shelf.pinchStartZoom * activeScale,
                                                 centroid.position.x - pdfFlick.contentX,
                                                 centroid.position.y - pdfFlick.contentY)
                            }
                        }
                        onContentYChanged: {
                            if (shelf.mode === "reader" && shelf.pdfAspects.length > 0) {
                                const visible = shelf.pageAt(contentY + 4)
                                if (visible !== shelf.page) shelf.page = visible
                            }
                        }
                        Column {
                            id: viewerCol
                            width: Math.max(40, Math.round((pdfFlick.width) * shelf.zoom))
                            spacing: 10
                            Repeater {
                                model: shelf.pdfAspects
                                delegate: Rectangle {
                                    id: pdfPageDelegate
                                    required property int index
                                    required property var modelData
                                    width: viewerCol.width
                                    height: width / modelData
                                    color: "white"
                                    border.color: app.line
                                    // render the visible pages plus one neighbor above
                                    // and below; everything further keeps a blank paper
                                    // rectangle, which caps total rendered pixels
                                    readonly property bool near: {
                                        const slack = height + 120
                                        const top = pdfFlick.contentY - slack
                                        const bottom = pdfFlick.contentY + pdfFlick.height + slack
                                        return (y + height) >= top && y <= bottom
                                    }
                                    // physical pixels the on-screen size needs at the
                                    // SETTLED zoom times devicePixelRatio, quantized so
                                    // sub-pixel drift never re-renders, capped for memory
                                    readonly property int renderWidth: {
                                        const dpr = Screen.devicePixelRatio || 1
                                        const need = pdfFlick.width * shelf.settledZoom * dpr
                                        return Math.max(160, Math.min(2000, Math.round(need / 40) * 40))
                                    }
                                    Image {
                                        id: pdfPageImage
                                        objectName: "shelfPdfPageImage"
                                        anchors.fill: parent
                                        fillMode: Image.PreserveAspectFit
                                        asynchronous: true
                                        source: pdfPageDelegate.near && shelf.current.path
                                            ? "data:image/png;base64," + localChat.pdfPagePng(
                                                  "file://" + shelf.current.path,
                                                  pdfPageDelegate.index + 1,
                                                  pdfPageDelegate.renderWidth)
                                            : ""
                                    }
                                    Txt {
                                        anchors.centerIn: parent
                                        visible: pdfPageImage.status !== Image.Ready
                                        text: "Page " + (pdfPageDelegate.index + 1)
                                        size: 11; color: "#8A8A8A"
                                    }
                                }
                            }
                        }
                    }
                    // Ctrl+wheel must be caught before the flickable's own wheel
                    // scroll, so it sits in an overlay above the pages. Plain
                    // wheel is rejected and falls through to the flickable.
                    MouseArea {
                        anchors.fill: pdfFlick
                        acceptedButtons: Qt.NoButton
                        onWheel: wheel => {
                            if (!(wheel.modifiers & Qt.ControlModifier)) { wheel.accepted = false; return }
                            const dy = wheel.angleDelta.y !== 0 ? wheel.angleDelta.y : wheel.pixelDelta.y * 4
                            if (dy !== 0)
                                shelf.zoomAt(shelf.zoom * (dy > 0 ? 1.15 : 1 / 1.15), wheel.x, wheel.y)
                            wheel.accepted = true
                        }
                    }
                }
                Rectangle {
                    visible: shelf.current.kind === "text"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    color: app.inset; radius: 10; border.color: app.line; clip: true
                    Flickable {
                        anchors { fill: parent; margins: 8 }
                        contentHeight: pageContent.height
                        clip: true; boundsBehavior: Flickable.StopAtBounds
                        Column {
                            id: pageContent
                            width: parent.width
                            spacing: 6
                            TextEdit {
                                objectName: "shelfPageText"
                                width: parent.width
                                readOnly: true; selectByMouse: true
                                wrapMode: TextEdit.Wrap
                                font.family: "monospace"
                                font.pixelSize: 12
                                color: app.ink
                                textFormat: TextEdit.PlainText
                                text: shelf.pageDataCache.text || ""
                            }
                        }
                    }
                }
                // range picker: collapsed behind the Range button in the action bar
                ColumnLayout {
                    visible: shelf.rangeOpen
                    Layout.fillWidth: true; spacing: 5
                    RowLayout {
                        Layout.fillWidth: true; spacing: 5
                        Txt { text: "Pages"; size: 11; color: app.muted }
                        Stepper {
                            objectName: "shelfRangeFrom"
                            compact: true
                            from: 1; to: Math.max(1, shelf.current.count || 1); value: shelf.rangeFrom
                            onValueChanged: shelf.rangeFrom = value
                        }
                        Txt { text: "\u2013"; size: 12; color: app.muted }
                        Stepper {
                            objectName: "shelfRangeTo"
                            compact: true
                            from: 1; to: Math.max(1, shelf.current.count || 1); value: shelf.rangeTo
                            onValueChanged: shelf.rangeTo = value
                        }
                        Item { Layout.fillWidth: true }
                    }
                    Btn {
                        objectName: "shelfSendRange"
                        Layout.fillWidth: true
                        text: "Send pages " + Math.min(shelf.rangeFrom, shelf.rangeTo) + "\u2013"
                              + Math.min(shelf.current.count || 1, Math.max(shelf.rangeFrom, shelf.rangeTo)) + " to chat"
                        size: 12; height: 30; ink: app.ink; outline: app.line
                        tip: "Send a range of up to 4 pages to the chat"
                        onClicked: {
                            const from = Math.min(shelf.rangeFrom, shelf.rangeTo)
                            const to = Math.min(shelf.current.count || 1, Math.max(shelf.rangeFrom, shelf.rangeTo))
                            if (to - from > 3) { app.toast("At most 4 pages at once."); return }
                            shelf.sendPages(from, to)
                            shelf.rangeOpen = false
                        }
                    }
                }
                // ---------- bottom action bar ----------
                RowLayout {
                    Layout.fillWidth: true; spacing: 6
                    Btn {
                        objectName: "shelfSendPage"
                        Layout.fillWidth: true
                        text: "Send page " + shelf.page; size: 13; height: 34
                        ink: app.accentText; fill: app.green; over: app.pressedGreen
                        tip: "Attach the page open now to the composer"
                        onClicked: shelf.sendPages(shelf.page, shelf.page)
                    }
                    Btn {
                        objectName: "shelfRangeToggle"
                        text: "Range"; size: 12; height: 34; ink: app.ink; outline: app.line
                        tip: "Send a range of up to 4 pages"
                        onClicked: shelf.rangeOpen = !shelf.rangeOpen
                    }
                    Btn {
                        objectName: "shelfLinkMemory"
                        visible: (!shelf.linkReview || (shelf.linkReview || []).length === 0) && !shelf.linkDescribing && !shelf.linkAlready
                        symbol: "bookmark"; iconSize: 14; ink: app.muted; width: 34; height: 34; outline: app.line
                        tip: "Link to memory from page " + shelf.page + " — nothing is saved before you Apply"
                        onClicked: shelf.linkHere()
                    }
                }
            }
        }
        DropArea {
            anchors.fill: parent
            onEntered: {
                drag.accepted = drag.hasUrls
                if (drag.hasUrls) shelf.dragHover = true
            }
            onExited: shelf.dragHover = false
            onDropped: drop => {
                shelf.dragHover = false
                if (drop.urls.length) {
                    shelf.pendingImport = true
                    localChat.shelfImport(drop.urls)
                    drop.accepted = true
                }
            }
        }
    }
}
