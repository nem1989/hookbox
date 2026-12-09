import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createHash, randomBytes } from 'node:crypto'
import { copyFile, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { createServer } from 'node:net'
import path from 'node:path'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'

const source = path.resolve(process.argv[2])
const dir = await mkdtemp(path.join(tmpdir(), 'Hookbox launcher '))

function windowsSubsystem(image) {
  assert.equal(image.readUInt16LE(0), 0x5a4d)
  const peHeader = image.readUInt32LE(0x3c)
  assert.equal(image.readUInt32LE(peHeader), 0x4550)
  const optionalHeader = peHeader + 24
  return image.readUInt16LE(optionalHeader + 68)
}

function checkConfig(configuration, valid) {
  const result = spawnSync(path.join(dir, 'hookbox.exe'), ['--config', configuration, '--check-config'], {
    cwd: tmpdir(), windowsHide: true, encoding: 'utf8', timeout: 5000,
  })
  assert.ifError(result.error)
  assert.equal(result.status, valid ? 0 : 2, result.stderr)
  if (valid) assert.match(result.stdout, /Configuration is valid/)
  else assert.match(result.stderr, /cannot resolve configuration/)
}

// Allocate distinct ports together so the fixture uses the configured bindings.
async function availablePorts() {
  const listeners = []
  try {
    for (let i = 0; i < 4; i++) {
      const listener = createServer()
      await new Promise((resolve, reject) => {
        listener.once('error', reject)
        listener.listen(0, '127.0.0.1', resolve)
      })
      listeners.push(listener)
    }
    return listeners.map(listener => listener.address().port)
  } finally {
    await Promise.all(listeners.map(listener => new Promise(resolve => listener.close(resolve))))
  }
}

async function exercise(port, adminPort, token, { allowRemote, secondConfig }) {
  const panel = `http://127.0.0.1:${adminPort}`
  const env = { ...process.env, HOOKBOX_ADMIN_SHA256: createHash('sha256').update(token).digest('hex') }
  const mode = allowRemote ? '--desktop-local' : '--no-gui'
  const child = spawn(path.join(dir, 'hookbox.exe'), [mode, '--config', path.join(dir, 'config.yaml')], {
    cwd: tmpdir(), env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
  })
  const closed = once(child,'close')
  const stdout = createInterface({ input: child.stdout })
  const handshake = once(stdout, 'line')
  let logs = ''
  child.stderr.on('data', data => { logs += data })
  try {
    for (let i = 0; !logs.includes('management=true'); i++) {
      assert.equal(child.exitCode, null, 'Server exited before the management port opened: ' + logs)
      assert.ok(i < 150, 'Timed out waiting for the management listener')
      await delay(100)
    }
    const health = await fetch(`http://127.0.0.1:${port}/healthz`)
    assert.equal((await health.json()).status, 'ok')
    assert.equal((await fetch(panel + '/')).status, 200)
    assert.equal((await fetch(panel + '/api/config')).status, 401)
    const reply = await fetch(panel + '/api/config', { headers: { Authorization: 'Bearer ' + token } })
    assert.equal(reply.status, 200)
    assert.equal(await reply.text(), await readFile(path.join(dir, 'config.yaml'), 'utf8'))
    // The server logs the address reported by the socket after binding.
    const binding = /\baddress=(\S+) management=true/.exec(logs)?.[1]
    if (allowRemote) {
      assert.ok(binding === `0.0.0.0:${adminPort}` || binding === `[::]:${adminPort}`, logs)
      const [line] = await Promise.race([handshake, delay(3000, undefined, { ref: false }).then(() => assert.fail('Missing desktop handshake'))])
      assert.deepEqual(JSON.parse(line), { panel_url: panel + '/' })
    } else {
      assert.equal(binding, `127.0.0.1:${adminPort}`)
    }
    assert.ok(logs.includes(`address=127.0.0.1:${port} management=false`), logs)
    if (secondConfig) {
      const competing = spawnSync(path.join(dir, 'hookbox.exe'), ['--desktop-local', '--config', secondConfig], {
        cwd: tmpdir(), env, windowsHide: true, input: '', encoding: 'utf8', timeout: 5000,
      })
      assert.ifError(competing.error)
      assert.equal(competing.status, 2)
      assert.match(competing.stderr, /Hookbox is already running/)
    }
  } finally {
    if (child.exitCode === null) child.kill()
    await closed
  }
}

try {
  const files = await readdir(source)
  assert.ok(!files.some(file => file.toLowerCase() === 'start hookbox.cmd'), 'The package starts directly from hookbox.exe.')
  assert.deepEqual(await readFile(path.join(source, 'LICENSE')), await readFile(new URL('../../LICENSE', import.meta.url)))
  const readme = await readFile(path.join(source, 'README.md'), 'utf8')
  assert.match(readme, /https:\/\/github\.com\/nem1989\/hookbox\/releases/)
  for (const file of ['hookbox.exe', 'config.example.yaml']) {
    await copyFile(path.join(source, file), path.join(dir, file))
  }
  if (process.argv.includes('--expect-gui')) {
    const executable = await readFile(path.join(dir, 'hookbox.exe'))
    assert.equal(windowsSubsystem(executable), 2, 'The desktop executable must use the Windows GUI subsystem.')
  }
  checkConfig(path.join(dir, 'config.example.yaml'), true)
  checkConfig(path.join(dir, 'missing.yaml'), false)
  const [firstHook, firstAdmin, nextHook, nextAdmin] = await availablePorts()
  const samplePath = path.join(dir, 'config.example.yaml')
  const sample = await readFile(samplePath, 'utf8')
  assert.match(sample, /^  port: 8080\s*$/m)
  assert.match(sample, /^  admin_port: 8081\s*$/m)
  const ports = (hook, admin) => sample.replace('port: 8080', 'port: ' + hook).replace('admin_port: 8081', 'admin_port: ' + admin)
  const example = ports(firstHook, firstAdmin)
  assert.match(sample, /^  admin_allow_remote: false\s*$/m)
  const custom = ports(nextHook, nextAdmin).replace('admin_allow_remote: false', 'admin_allow_remote: true')
  const secondConfig = path.join(dir, 'competing.yaml')
  await writeFile(secondConfig, custom)
  await writeFile(path.join(dir, 'config.yaml'), example)
  await exercise(firstHook, firstAdmin, randomBytes(32).toString('hex'), { allowRemote: false, secondConfig })
  assert.equal(await readFile(path.join(dir, 'config.yaml'), 'utf8'), example)
  await writeFile(path.join(dir, 'config.yaml'), custom)
  await exercise(nextHook, nextAdmin, randomBytes(32).toString('hex'), { allowRemote: true })
  assert.equal(await readFile(path.join(dir, 'config.yaml'), 'utf8'), custom)
} finally {
  await rm(dir, { recursive: true, force: true, maxRetries: 5 })
}
