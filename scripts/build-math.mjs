// Bundles desktop/math.mjs and every MathJax font file into desktop/math.js,
// a plain script that Qt's JS engine (desktop and Android) can run.
import {readdirSync, writeFileSync} from 'node:fs'
import {build} from 'esbuild'
import {transformSync} from '@babel/core'

const fonts = '@mathjax/mathjax-newcm-font/mjs/svg/dynamic'
const imports = readdirSync(`node_modules/${fonts}`).filter(name => name.endsWith('.js')).map(name => `import '${fonts}/${name}'`)
const {outputFiles} = await build({
    stdin: {contents: [...imports, "import './desktop/math.mjs'"].join('\n'), resolveDir: '.'},
    bundle: true, write: false, format: 'iife', platform: 'neutral', mainFields: ['module', 'main'], conditions: ['import'],
    target: 'es2018', logLevel: 'error',
    // Qt's engine has neither of these.
    banner: {js: 'this.globalThis||(this.globalThis=this);Object.hasOwn||(Object.hasOwn=function(o,k){return Object.prototype.hasOwnProperty.call(o,k)});'},
})
// Qt's engine loses `this` in arrow functions inside class constructors.
const {code} = transformSync(outputFiles[0].text, {
    configFile: false, babelrc: false, compact: true, minified: true,
    plugins: ['@babel/plugin-transform-arrow-functions', '@babel/plugin-transform-classes'],
})
writeFileSync('desktop/math.js', code)
