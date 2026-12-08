// Regenerate the Windows icon from the panel's Webhook mark.
// Run with Node.js after installing web dependencies, on Windows x64.
import { execFileSync } from 'node:child_process'
import { mkdtemp, readFile, rm, rmdir, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const { chromium } = requireWeb('playwright')
const { createElement } = requireWeb('react')
const { renderToStaticMarkup } = requireWeb('react-dom/server')
const { Webhook } = requireWeb('lucide-react')

const css = await readFile(new URL('../web/src/panel.css', import.meta.url), 'utf8')
const brand = renderToStaticMarkup(createElement('span', { className: 'brand-mark' },
  createElement(Webhook, { size: 23, strokeWidth: 2.4 })))
const sizes = [16, 24, 32, 48, 64, 128, 256]
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_EXECUTABLE,
  args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'],
})
const images = []
try {
  const page = await browser.newPage({ viewport: { width: 320, height: 320 } })
  for (const size of sizes) {
    await page.setContent(`<!doctype html><style>${css}
      html,body { background:transparent; overflow:hidden }
      .brand-mark { position:absolute; left:0; top:0; transform-origin:top left; transform:scale(${size / 33}) }
      </style>${brand}`)
    images.push(await page.screenshot({
      omitBackground: true,
      clip: { x: 0, y: 0, width: size, height: size },
    }))
  }
} finally {
  await browser.close()
}

const iconHeader = Buffer.alloc(6)
iconHeader.writeUInt16LE(1, 2) // ICO image type
iconHeader.writeUInt16LE(images.length, 4)
const directory = Buffer.alloc(16 * images.length)
const groupDirectory = Buffer.alloc(14 * images.length)
let offset = iconHeader.length + directory.length
for (const [index, image] of images.entries()) {
  const entry = directory.subarray(16 * index, 16 * (index + 1))
  entry[0] = entry[1] = sizes[index] % 256
  entry.writeUInt16LE(1, 4)
  entry.writeUInt16LE(32, 6)
  entry.writeUInt32LE(image.length, 8)
  entry.writeUInt32LE(offset, 12)
  offset += image.length
  entry.copy(groupDirectory, 14 * index, 0, 12)
  groupDirectory.writeUInt16LE(index + 1, 14 * index + 12)
}

function resource(type, id, data) {
  const header = Buffer.alloc(32)
  header.writeUInt32LE(data.length, 0)
  header.writeUInt32LE(header.length, 4)
  header.writeUInt16LE(0xffff, 8)
  header.writeUInt16LE(type, 10)
  header.writeUInt16LE(0xffff, 12)
  header.writeUInt16LE(id, 14)
  if (type !== 0) header.writeUInt16LE(0x1030, 20)
  return Buffer.concat([header, data, Buffer.alloc((4 - data.length % 4) % 4)])
}

function goResourceObject(object) {
  // CVTRES includes absolute compiler metadata that Go's PE linker rejects.
  // Strip it from the symbol table and update the section relocation indices.
  const symbolOffset = object.readUInt32LE(8)
  const symbolCount = object.readUInt32LE(12)
  const symbols = []
  const retained = new Map()
  let newCount = 0
  for (let index = 0; index < symbolCount;) {
    const offset = symbolOffset + 18 * index
    const count = 1 + object[offset + 17]
    if (object.readInt16LE(offset + 12) >= 0) {
      symbols.push(object.subarray(offset, offset + 18 * count))
      retained.set(index, newCount)
      newCount += count
    }
    index += count
  }
  const sectionCount = object.readUInt16LE(2)
  for (let section = 0; section < sectionCount; section++) {
    const header = 20 + 40 * section
    // The converter's discarded debug data contains local absolute paths.
    if (object.toString('ascii', header, header + 6) === '.debug') {
      const start = object.readUInt32LE(header + 20)
      const length = object.readUInt32LE(header + 16)
      object.fill(0, start, start + length)
    }
    const relocationTable = object.readUInt32LE(header + 24)
    const relocationCount = object.readUInt16LE(header + 32)
    for (let index = 0; index < relocationCount; index++) {
      const location = relocationTable + 10 * index + 4
      const remapped = retained.get(object.readUInt32LE(location))
      if (remapped === undefined) throw new Error('Unexpected relocation to an absolute compiler symbol')
      object.writeUInt32LE(remapped, location)
    }
  }
  object.writeUInt32LE(0, 4)
  object.writeUInt32LE(newCount, 12)
  return Buffer.concat([object.subarray(0, symbolOffset), ...symbols, object.subarray(symbolOffset + 18 * symbolCount)])
}

// An MS .res file begins with a null header and contains the RT_ICON frames
// and the RT_GROUP_ICON entry that associates them with the application.
const iconResource = Buffer.concat([
  resource(0, 0, Buffer.alloc(0)),
  ...images.map((image, index) => resource(3, index + 1, image)),
  resource(14, 1, Buffer.concat([iconHeader, groupDirectory])),
])
const stage = await mkdtemp(join(tmpdir(), 'hookbox-icon-'))
const input = join(stage, 'hookbox.res')
const output = join(stage, 'hookbox.obj')
try {
  await writeFile(input, iconResource)
  const cvtres = join(process.env.SystemRoot, 'Microsoft.NET', 'Framework64', 'v4.0.30319', 'cvtres.exe')
  execFileSync(cvtres, ['/NOLOGO', '/MACHINE:X64', `/OUT:${output}`, input], { stdio: 'inherit' })
  await writeFile(new URL('hookbox.ico', import.meta.url), Buffer.concat([iconHeader, directory, ...images]))
  await writeFile(new URL('../cmd/hookbox/icon_windows_amd64.syso', import.meta.url),
    goResourceObject(await readFile(output)))
} finally {
  await rm(input, { force: true })
  await rm(output, { force: true })
  await rmdir(stage)
}
