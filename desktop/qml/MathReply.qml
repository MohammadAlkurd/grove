import QtQuick
import QtQuick.Controls.Basic

Column {
    id: reply
    required property string sourceText
    required property var parts
    required property int size
    property bool raw: false
    signal copyRequested()
    spacing: 8

    // Match New Computer Modern's x-height to the surrounding DM Sans text.
    readonly property real mathEm: size * 1.15
    function imageUrl(part) {
        const svg = part.svg.replace(/currentColor/g, String(app.ink))
            .replace(/width="[^"]+" height="[^"]+"/, `width="${Math.ceil(part.w*mathEm*2)}" height="${Math.ceil(part.h*mathEm*2)}"`)
        return "data:image/svg+xml;base64," + Qt.btoa(svg)
    }
    function formatInline(line) {
        return line.replace(/`[^`]*`|\*\*([^*\n]+?)\*\*/g,
            (all, body) => body && body.trim() ? "<b>" + body.trim() + "</b>" : all)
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
            let lines = []
            function emitLines() {
                const paragraph = lines.join("<br>").replace(/^(<br>)+|(<br>)+$/g, "")
                if (paragraph) rows.push({html: paragraph})
                lines = []
            }
            for (const line of html.split(/\r?\n/)) {
                const heading = line.match(/^ {0,3}(#{1,6})[ \t]+(.+?)\s*$/)
                if (!heading) { lines.push(formatInline(line)); continue }
                emitLines()
                const title = heading[2].replace(/[ \t]+#+$/, "").replace(/^\*\*(.+)\*\*$/, "$1")
                rows.push({html: title, level: heading[1].length})
            }
            emitLines()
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
            sourceComponent: modelData.url ? equation : modelData.lang !== undefined ? codeBlock : paragraph
            Component {
                id: paragraph
                TextEdit {
                    objectName: "replyText"
                    width: row.width
                    height: implicitHeight
                    readOnly: true
                    selectByMouse: true
                    font.family: app.sans
                    font.pixelSize: Math.round(reply.size + (row.modelData.level ? Math.max(1, 7 - row.modelData.level * 1.5) : 0))
                    font.weight: row.modelData.level ? Font.Bold : Font.Normal
                    color: app.ink
                    textFormat: row.modelData.html ? TextEdit.RichText : TextEdit.PlainText
                    text: row.modelData.html || row.modelData.plain || ""
                    wrapMode: TextEdit.Wrap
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
        spacing: 4
        Btn {
            objectName: "toggleLatex"
            visible: reply.parts.length > 0
            text: reply.raw ? "Show equations" : "Show LaTeX"
            size: 12; height: 28; pad: 9; fill: app.mint; ink: app.green
            onClicked: reply.raw = !reply.raw
        }
        Btn {
            objectName: "copyReply"
            symbol: "copy"; tip: "Copy reply"; ink: app.muted; height: 28; width: 28; iconSize: 15
            onClicked: reply.copyRequested()
        }
    }
}
