import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Column {
    id: reply
    required property string sourceText
    required property var parts
    required property int size
    property bool raw: false
    property string footerText: ""
    property bool showFooter: true
    signal copyRequested()
    spacing: 8

    // Match New Computer Modern's x-height to the surrounding DM Sans text.
    readonly property real mathEm: size * 1.15
    function imageUrl(part) {
        const svg = part.svg.replace(/currentColor/g, String(app.ink))
            .replace(/width="[^"]+" height="[^"]+"/, `width="${Math.ceil(part.w*mathEm*2)}" height="${Math.ceil(part.h*mathEm*2)}"`)
        return "data:image/svg+xml;base64," + Qt.btoa(svg)
    }

    // ---- inline markdown ------------------------------------------------------
    // Input is already HTML-escaped model prose; only markup generated here can
    // become rich text. Inline math <img> placeholders contain none of the
    // characters this formatter acts on, so they pass through untouched.
    function formatInline(line) {
        const codes = []
        line = line.replace(/`([^`]*)`/g, (all, body) => {
            codes.push(body)
            return "\x00" + (codes.length - 1) + "\x00"
        })
        // unbalanced leading star runs: **title or ***title** with no closing
        // run of the same length — drop the leftover stars, treat as bold
        const lead = line.match(/^(\*{1,3})(?=\S)/)
        if (lead) {
            const rest = line.slice(lead[1].length)
            const closer = new RegExp("\\*{" + lead[1].length + "}(?![*])")
            if (!closer.test(rest)) {
                line = "<b>" + rest.replace(/\*{1,3}\s*$/, "") + "</b>"
                return restoreCodes(line, codes)
            }
        }
        line = line.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
            (all, text, url) => '<a href="' + url + '">' + text + '</a>')
        line = line.replace(/(^|[\s(])(https?:\/\/[^\s<)]+?)([.,;:!?]*)(?=$|[\s)<])/g,
            (all, lead, url, tail) => lead + '<a href="' + url + '">' + url + '</a>' + tail)
        line = line.replace(/\*\*\*(\S(?:[^*]*\S)?)\*\*\*/g, "<b><i>$1</i></b>")
        line = line.replace(/\*\*(\S(?:[^*]*\S)?)\*\*/g, "<b>$1</b>")
        line = line.replace(/~~(\S(?:[^~]*\S)?)~~/g, "<s>$1</s>")
        // content edges must not be stars either: otherwise the second star
        // of a malformed ** run opens spurious italics (** spaced ** stays literal)
        line = line.replace(/\*([^\s*](?:[^*]*[^\s*])?)\*/g, "<i>$1</i>")
        // underscore italics only at word boundaries: snake_case stays literal
        line = line.replace(/(^|[^\w])_(\S(?:[^_]*\S)?)_(?![\w])/g, "$1<i>$2</i>")
        return restoreCodes(line, codes)
    }
    function restoreCodes(line, codes) {
        return line.replace(/\x00(\d+)\x00/g, (all, index) =>
            '<font face="monospace">' + codes[Number(index)] + '</font>')
    }

    // ---- block structure -------------------------------------------------------
    function isTableSeparator(line) {
        const trimmed = line.trim()
        if (!/^\|?[\s:|-]+\|?$/.test(trimmed))
            return false
        return trimmed.indexOf("-") >= 0 && trimmed.indexOf("|") >= 0
    }
    function splitTableRow(line) {
        let text = line.trim()
        if (text.startsWith("|")) text = text.slice(1)
        if (text.endsWith("|")) text = text.slice(0, -1)
        return text.split("|").map(cell => cell.trim())
    }
    function tableCells(header, body) {
        const cells = []
        const totalRows = body.length + 1
        for (const cell of header)
            cells.push({html: cell, head: true, sep: false})
        for (let r = 0; r < body.length; r++)
            for (const cell of body[r])
                cells.push({html: cell, head: false, sep: r < body.length - 1})
        return cells
    }
    function splitFences(source) {
        const segments = []
        const lines = source.split(/\r?\n/)
        let text = []
        let fence = null
        function flushText() {
            if (text.length) {
                segments.push({text: text.join("\n")})
                text = []
            }
        }
        for (const line of lines) {
            if (!fence) {
                const open = line.match(/^ {0,3}(`{3,}|~{3,})[ \t]*([A-Za-z0-9_+.-]*)[ \t]*$/)
                if (open) {
                    flushText()
                    fence = {marker: open[1], lang: (open[2] || "").toLowerCase(), lines: []}
                } else text.push(line)
                continue
            }
            const close = line.match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/)
            if (close && close[1][0] === fence.marker[0] && close[1].length >= fence.marker.length) {
                segments.push({code: fence.lines.join("\n"), lang: fence.lang})
                fence = null
            } else fence.lines.push(line)
        }
        if (fence) segments.push({code: fence.lines.join("\n"), lang: fence.lang})
        flushText()
        return segments
    }
    function layoutParts() {
        if (raw) return [{plain: sourceText}]
        const rows = []
        let html = ""
        function flush() {
            const lines = html.split(/\r?\n/)
            let para = []
            function emitPara() {
                const paragraph = para.join("<br>").replace(/^(<br>)+|(<br>)+$/g, "")
                if (paragraph) rows.push({html: paragraph})
                para = []
            }
            let i = 0
            while (i < lines.length) {
                const line = lines[i]
                const heading = line.match(/^ {0,3}(#{1,6})[ \t]+(.+?)\s*$/)
                if (heading) {
                    emitPara()
                    rows.push({html: formatInline(heading[2].replace(/[ \t]+#+$/, "")), level: heading[1].length})
                    i++
                    continue
                }
                if (/^ {0,3}((\*[ \t]*){3,}|(-[ \t]*){3,}|(_[ \t]*){3,})$/.test(line)) {
                    emitPara()
                    rows.push({rule: true})
                    i++
                    continue
                }
                if (/^ {0,3}&gt;[ \t]?/.test(line)) {
                    emitPara()
                    const qlines = []
                    while (i < lines.length) {
                        const quote = lines[i].match(/^ {0,3}&gt;[ \t]?(.*)$/)
                        if (!quote) break
                        qlines.push(formatInline(quote[1]))
                        i++
                    }
                    rows.push({quote: qlines.join("<br>")})
                    continue
                }
                const item = line.match(/^ {0,3}([-*+]|\d{1,3}[.)])[ \t]+(.*)$/)
                if (item) {
                    emitPara()
                    rows.push({html: formatInline(item[2]),
                               bullet: /^\d/.test(item[1]) ? item[1] : "•"})
                    i++
                    continue
                }
                if (line.indexOf("|") >= 0 && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
                    emitPara()
                    const header = splitTableRow(line).map(formatInline)
                    i += 2
                    const body = []
                    while (i < lines.length && lines[i].trim() && lines[i].indexOf("|") >= 0) {
                        body.push(splitTableRow(lines[i]).map(formatInline))
                        i++
                    }
                    rows.push({tableHeader: header, tableBody: body, tableCols: header.length,
                               tableCells: tableCells(header, body)})
                    continue
                }
                para.push(formatInline(line))
                i++
            }
            emitPara()
            html = ""
        }
        for (const part of (parts.length ? parts : [{source: sourceText}])) {
            if (!part.svg) {
                // Only markup generated here can become rich text, never model prose.
                for (const segment of splitFences(part.source)) {
                    if (segment.code !== undefined) {
                        flush()
                        rows.push({code: segment.code, lang: segment.lang})
                    } else {
                        html += segment.text.replace(/&/g, "&amp;").replace(/</g, "&lt;")
                            .replace(/>/g, "&gt;")
                    }
                }
                continue
            }
            const w = Math.max(1, Math.round(part.w * mathEm))
            const h = Math.max(1, Math.round(part.h * mathEm))
            const url = imageUrl(part)
            if (part.display || w > width) {
                flush()
                rows.push({url, w, h, source: part.source})
            } else {
                html += `<img width="${w}" height="${h}" src="${url}" align="middle">`
            }
        }
        flush()
        return rows
    }

    Repeater {
        model: reply.layoutParts()
        Loader {
            id: row
            required property var modelData
            width: reply.width
            sourceComponent: modelData.url ? equation
                : modelData.lang !== undefined ? codeBlock
                : modelData.rule ? ruleLine
                : modelData.quote !== undefined ? quoteBlock
                : modelData.tableCells !== undefined ? tableBlock
                : modelData.bullet !== undefined ? bulletRow
                : paragraph
            Component {
                id: paragraph
                TextEdit {
                    objectName: "replyText"
                    width: row.width
                    height: implicitHeight
                    readOnly: true
                    selectByMouse: true
                    font.family: app.sans
                    font.pixelSize: row.modelData.level ? Math.min([0, 20, 18, 16][Math.min(3, row.modelData.level)], Math.round(reply.size + Math.max(1, 7 - row.modelData.level * 1.5))) : reply.size
                    font.weight: row.modelData.level ? Font.Bold : Font.Normal
                    color: app.ink
                    textFormat: row.modelData.html ? TextEdit.RichText : TextEdit.PlainText
                    text: row.modelData.html || row.modelData.plain || ""
                    wrapMode: TextEdit.Wrap
                    onLinkActivated: link => { if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link) }
                    HoverHandler { cursorShape: parent.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor }
                }
            }
            Component {
                id: bulletRow
                Row {
                    width: row.width
                    spacing: 9
                    Txt {
                        text: row.modelData.bullet
                        size: reply.size; color: app.ink
                        width: 20; horizontalAlignment: Text.AlignRight
                    }
                    TextEdit {
                        objectName: "replyText"
                        width: parent.width - 29
                        height: implicitHeight
                        readOnly: true
                        selectByMouse: true
                        font.family: app.sans
                        font.pixelSize: reply.size
                        color: app.ink
                        textFormat: TextEdit.RichText
                        text: row.modelData.html || ""
                        wrapMode: TextEdit.Wrap
                        onLinkActivated: link => { if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link) }
                        HoverHandler { cursorShape: parent.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor }
                    }
                }
            }
            Component {
                id: quoteBlock
                Row {
                    width: row.width
                    spacing: 12
                    Rectangle { width: 3; height: quoteText.height; radius: 1; color: app.line }
                    TextEdit {
                        id: quoteText
                        width: parent.width - 15
                        height: implicitHeight
                        readOnly: true
                        selectByMouse: true
                        font.family: app.sans
                        font.pixelSize: reply.size
                        color: app.muted
                        textFormat: TextEdit.RichText
                        text: row.modelData.quote || ""
                        wrapMode: TextEdit.Wrap
                        onLinkActivated: link => { if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link) }
                        HoverHandler { cursorShape: parent.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor }
                    }
                }
            }
            Component {
                id: ruleLine
                Rectangle {
                    width: row.width; height: 1; color: app.line
                }
            }
            Component {
                id: tableBlock
                Item {
                    width: row.width
                    height: tableFlick.implicitHeight
                    Flickable {
                        objectName: "tableScroll"
                        id: tableFlick
                        width: parent.width
                        implicitHeight: tableOuter.height + (contentWidth > width ? 14 : 2)
                        contentWidth: tableOuter.width
                        contentHeight: tableOuter.height
                        flickableDirection: Flickable.HorizontalFlick
                        boundsBehavior: Flickable.StopAtBounds
                        clip: true
                        ScrollBar.horizontal: ScrollBar {
                            policy: tableOuter.width > row.width ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                        }
                        Rectangle {
                            objectName: "tableText"
                            id: tableOuter
                            width: tableGrid.width + 2
                            height: tableGrid.height + 2
                            radius: 8
                            color: "transparent"
                            border.color: app.line
                            border.width: 1
                            clip: true
                            GridLayout {
                                id: tableGrid
                                x: 1; y: 1
                                columns: row.modelData.tableCols || 1
                                columnSpacing: 0
                                rowSpacing: 0
                                Repeater {
                                    model: row.modelData.tableCells || []
                                    Rectangle {
                                        required property var modelData
                                        implicitWidth: tableCellText.implicitWidth + 24
                                        implicitHeight: tableCellText.implicitHeight + 14
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        color: modelData.head ? app.inset : "transparent"
                                        Rectangle {
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            anchors.bottom: parent.bottom
                                            height: 1
                                            color: app.line
                                            visible: modelData.head || modelData.sep
                                        }
                                        TextEdit {
                                            id: tableCellText
                                            anchors.centerIn: parent
                                            width: implicitWidth
                                            height: implicitHeight
                                            readOnly: true
                                            selectByMouse: true
                                            font.family: app.sans
                                            font.pixelSize: reply.size
                                            font.weight: modelData.head ? Font.DemiBold : Font.Normal
                                            color: app.ink
                                            verticalAlignment: TextEdit.AlignVCenter
                                            textFormat: TextEdit.RichText
                                            text: modelData.html || ""
                                            wrapMode: TextEdit.NoWrap
                                            onLinkActivated: link => { if (/^https?:\/\//.test(link)) Qt.openUrlExternally(link) }
                                            HoverHandler { cursorShape: parent.hoveredLink ? Qt.PointingHandCursor : Qt.IBeamCursor }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            Component {
                id: codeBlock
                CodeBlock {
                    width: row.width
                    code: row.modelData.code || ""
                    lang: row.modelData.lang || ""
                }
            }
            Component {
                id: equation
                Flickable {
                    objectName: "equation"
                    implicitHeight: row.modelData.h + (contentWidth > width ? 17 : 10)
                    contentWidth: row.modelData.w
                    contentHeight: height
                    flickableDirection: Flickable.HorizontalFlick
                    boundsBehavior: Flickable.StopAtBounds
                    clip: true
                    ScrollBar.horizontal: ScrollBar {
                        policy: row.modelData.w > reply.width ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                    }
                    Image {
                        y: 5; width: row.modelData.w; height: row.modelData.h
                        source: row.modelData.url
                        Accessible.name: row.modelData.source
                    }
                }
            }
        }
    }
    Row {
        visible: reply.showFooter
        spacing: 8
        Txt {
            visible: !!reply.footerText
            text: reply.footerText
            size: 12; color: app.muted
            anchors.verticalCenter: parent.verticalCenter
            elide: Text.ElideRight
        }
        Item { width: 4 }
        Btn {
            objectName: "toggleLatex"
            visible: reply.parts.length > 0
            text: reply.raw ? "Show equations" : "Show LaTeX"
            size: 12; height: 28; pad: 6; fill: "transparent"; ink: app.muted
            onClicked: reply.raw = !reply.raw
        }
        Btn {
            objectName: "copyReply"
            symbol: "copy"; tip: "Copy reply"; ink: app.muted; height: 28; width: 28; iconSize: 15
            onClicked: reply.copyRequested()
        }
    }
}
