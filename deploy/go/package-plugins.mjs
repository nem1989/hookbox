import { spawnSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { chmod, copyFile, lstat, mkdir, readFile, rename, rm } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const repo = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const [output, from] = process.argv.slice(2)
if (!output) throw Error('Usage: node deploy/go/package-plugins.mjs OUTPUT [BUILT_DISTRIBUTION]')

const pluginRoot = resolve(output, 'plugins')
await mkdir(pluginRoot, { recursive: true })
if (!(await lstat(pluginRoot)).isDirectory()) throw Error('Plugin root must be a regular directory: ' + pluginRoot)

const shipped = ['powershell', 'python', 'vsphere']
for (const id of shipped) {
  const source = from ? resolve(from, 'plugins', id) : join(repo, 'plugins', id)
  const dir = join(pluginRoot, id)
  const manifestPath = join(source, 'plugin.json')
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'))
  if (manifest.id !== id || manifest.api_version !== 2 || manifest.entrypoint !== 'plugin.wasm') {
    throw Error('Unexpected bundled package ' + id)
  }
  await mkdir(dir, { recursive: true })
  if (!(await lstat(dir)).isDirectory()) throw Error('Bundled package directory must be a regular directory: ' + dir)

  const destinationManifest = join(dir, 'plugin.json')
  let removeLegacyProvider = false
  try {
    const previous = JSON.parse(await readFile(destinationManifest, 'utf8'))
    removeLegacyProvider = previous.id === id && previous.api_version === 1 &&
      previous.entrypoint === 'provider' && !previous.interpreter
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }

  const staged = join(dir, '.plugin-' + randomUUID())
  const stagedManifest = staged + '.json'
  try {
    if (from) {
      await copyFile(join(source, manifest.entrypoint), staged)
    } else {
      const build = spawnSync('go', ['build', '-trimpath', '-buildmode=c-shared', '-o', staged, './plugins/' + id], {
        cwd: repo,
        stdio: 'inherit',
        env: { ...process.env, GOOS: 'wasip1', GOARCH: 'wasm', CGO_ENABLED: '0' },
      })
      if (build.error || build.status !== 0) throw build.error || Error('WASM build failed for ' + id)
    }
    if (process.platform !== 'win32') await chmod(staged, 0o644)
    await copyFile(manifestPath, stagedManifest)
    await rename(staged, join(dir, manifest.entrypoint))
    await rename(stagedManifest, destinationManifest)

    // Drop the exact old entry points after migrating our own v1 packages.
    if (removeLegacyProvider) {
      for (const name of ['provider.exe', 'provider']) {
        const path = join(dir, name)
        const info = await lstat(path).catch(error => {
          if (error.code !== 'ENOENT') throw error
        })
        if (info?.isFile()) await rm(path)
      }
    }
  } finally {
    await rm(staged, { force: true })
    await rm(stagedManifest, { force: true })
  }
}
