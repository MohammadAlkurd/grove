// MathJax typesetting for Grove. scripts/build-math.mjs bundles this with every
// font file into desktop/math.js, which desktop/typeset.py runs in Qt's JS engine,
// so the PC and Android draw the same SVGs. groveMath(text) returns JSON: a list
// of {source} text parts and {source, svg, display, w, h} formulas, or [] if
// nothing rendered.
import {mathjax} from '@mathjax/src/js/mathjax.js'
import {TeX} from '@mathjax/src/js/input/tex.js'
import {SVG} from '@mathjax/src/js/output/svg.js'
import {liteAdaptor} from '@mathjax/src/js/adaptors/liteAdaptor.js'
import {RegisterHTMLHandler} from '@mathjax/src/js/handlers/html.js'
import '@mathjax/src/js/input/tex/ams/AmsConfiguration.js'

mathjax.asyncLoad = () => {}  // every font file is bundled in
mathjax.asyncIsSynchronous = true
const adaptor = liteAdaptor()
RegisterHTMLHandler(adaptor)
const texInput = new TeX({packages: ['base', 'ams'], maxMacros: 500, maxBuffer: 8192})
const doc = mathjax.document('', {
    InputJax: texInput,
    OutputJax: new SVG({fontCache: 'none', linebreaks: {inline: false}})
})
doc.outputJax.font.loadDynamicFilesSync()

function formula(source, tex, display) {
    try {
        // Delimiters control placement, not the size of fractions and their contents.
        const container = doc.convert(tex.trim(), {display: true})
        // data-latex attributes embed the raw TeX source — including characters
        // like < that are invalid inside XML attribute values. Browsers tolerate
        // it, but Qt's strict XML parser rejects the whole SVG and renders a
        // blank image. They carry nothing the rendering needs: strip them all.
        const svg = adaptor.innerHTML(container).replace(/ data-latex="[^"]*"/g, '')
        const box = svg.match(/viewBox="[-.\d]+ [-.\d]+ ([.\d]+) ([.\d]+)"/)
        if (!box || svg.includes('data-mjx-error=') || svg.length > 500000) return {source}
        // MathJax's SVG coordinates use 1000 units per em.
        return {source, svg, display, w: Number(box[1]) / 1000, h: Number(box[2]) / 1000}
    } catch {
        return {source}
    }
}

// Ignore code, skip a lone "$$", and don't pair currency amounts such as "$5 and $10".
const tokens = /```[\s\S]*?(?:```|$)|`[^`\n]*`|\\\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$\$([\s\S]+?)\$\$|\$\$|\$((?:\\\$|[^$`\n])+?)\$(?![\d$])/g
globalThis.groveMath = function (text) {
    texInput.reset()  // forget \label names from earlier text
    const parts = []
    let offset = 0
    tokens.lastIndex = 0
    for (let match; (match = tokens.exec(text));) {
        const [source, block, inline, dollars, single] = match
        const tex = block ?? inline ?? dollars ?? single
        if (!tex?.trim()) continue
        if (single && /^\s*\d[\d,.]*\s+[a-z]{2,}\b/i.test(single)) continue
        if (match.index > offset) parts.push({source: text.slice(offset, match.index)})
        parts.push(formula(source, tex, block !== undefined || dollars !== undefined))
        offset = match.index + source.length
    }
    if (offset < text.length) parts.push({source: text.slice(offset)})
    return JSON.stringify(parts.some(p => p.svg) ? parts : [])
}
