import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const script = fileURLToPath(new URL('./package-plugins.mjs', import.meta.url))
const root = await mkdtemp(join(tmpdir(), 'hookbox-test-package-'))
const source = join(root, 'staging')
const output = join(root, 'installed')
const installed = id => join(output, 'plugins', id)
const wasm = Uint8Array.of(0, 0x61, 0x73, 0x6d, 1, 0, 0, 0)

async function putManifest(dir, manifest) {
  await mkdir(dir, { recursive: true })
  await writeFile(join(dir, 'plugin.json'), JSON.stringify(manifest))
}

try {
  for (const id of ['powershell', 'python', 'vsphere']) {
    const staged = join(source, 'plugins', id)
    await putManifest(staged, { id, api_version: 2, entrypoint: 'plugin.wasm' })
    await writeFile(join(staged, 'plugin.wasm'), wasm)
  }
  await putManifest(installed('vsphere'), { id: 'vsphere', api_version: 1, entrypoint: 'provider' })
  await writeFile(join(installed('vsphere'), 'provider.exe'), 'old Windows provider')
  await writeFile(join(installed('vsphere'), 'provider'), 'old Linux provider')
  await writeFile(join(installed('vsphere'), 'settings.json'), 'local settings')
  await putManifest(installed('third-party'), { id: 'third-party', api_version: 1, entrypoint: 'provider' })
  await writeFile(join(installed('third-party'), 'provider.exe'), 'third-party plugin')
  const config = join(output, 'config.yaml')
  await writeFile(config, 'existing config')

  execFileSync(process.execPath, [script, output, source])

  for (const id of ['powershell', 'python', 'vsphere']) {
    const manifest = JSON.parse(await readFile(join(installed(id), 'plugin.json'), 'utf8'))
    assert.equal(manifest.api_version, 2)
    assert.deepEqual(new Uint8Array(await readFile(join(installed(id), manifest.entrypoint))), wasm)
  }
  await assert.rejects(readFile(join(installed('vsphere'), 'provider.exe')), { code: 'ENOENT' })
  await assert.rejects(readFile(join(installed('vsphere'), 'provider')), { code: 'ENOENT' })
  assert.equal(await readFile(join(installed('vsphere'), 'settings.json'), 'utf8'), 'local settings')
  assert.equal(await readFile(join(installed('third-party'), 'provider.exe'), 'utf8'), 'third-party plugin')
  assert.equal(await readFile(config, 'utf8'), 'existing config')
} finally {
  await rm(root, { recursive: true, force: true })
}
