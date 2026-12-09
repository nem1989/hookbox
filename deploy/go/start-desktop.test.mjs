import assert from 'node:assert/strict'
import { execFileSync, spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { copyFile, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from '../../web/node_modules/playwright/index.mjs'

// A configured service selects service mode. The test only starts its own local server.
const service = spawnSync('sc.exe', ['query', 'Hookbox'], { windowsHide: true })
if (service.status !== 1060) {
  console.log('Skipped the desktop local-mode test because Hookbox service absence could not be established.')
  process.exit(0)
}

const source = resolve(process.argv[2])
const dir = await mkdtemp(join(tmpdir(), 'Hookbox desktop '))
const reservations = []
let desktop, exited, browser

async function reservePort() {
  const socket = createServer()
  await new Promise((resolve, reject) => {
    socket.once('error', reject)
    socket.listen(0, '127.0.0.1', resolve)
  })
  reservations.push(socket)
  return socket.address().port
}

async function waitFor(probe, reason) {
  for (let attempt = 0; attempt < 120; attempt++) {
    assert.equal(desktop.exitCode, null, 'The launch process exited: ' + reason)
    if (await probe()) return
    await delay(250)
  }
  assert.fail(reason)
}

function closeDesktop() {
  // Match a direct child of the freshly started fixture only. Closing the
  // visible window lets it shut down its local worker and both listeners.
  execFileSync('pwsh.exe', ['-NoProfile', '-Command', `
    $hostId=[int]$env:HOOKBOX_SMOKE_HOST_PID
    for ($attempt=0; $attempt -lt 8; $attempt++) {
      $windows=@(Get-Process -Name dotnet,HookboxDesktop -ErrorAction SilentlyContinue |
        Where-Object { $_.Parent.Id -eq $hostId })
      if ($windows.Count -eq 1 -and $windows[0].CloseMainWindow()) { exit 0 }
      Start-Sleep -Milliseconds 250
    }
    Write-Error 'Could not close the Hookbox fixture window.'
    exit 1
  `], { env: { ...process.env, HOOKBOX_SMOKE_HOST_PID: String(desktop.pid) }, windowsHide: true, timeout: 5000, stdio: 'inherit' })
}

try {
  const [hook, management, debug, secondHook, secondManagement] = await Promise.all(Array.from({ length: 5 }, reservePort))
  await Promise.all(reservations.map(socket => new Promise(resolve => socket.close(resolve))))
  const executable = join(dir, 'hookbox.exe')
  const configuration = join(dir, 'config.yaml')
  const sample = await readFile(join(source, 'config.example.yaml'), 'utf8')
  const customized = sample
    .replace('port: 8080', 'port: ' + hook)
    .replace('admin_port: 8081', 'admin_port: ' + management)
    .replace('admin_allow_remote: false', 'admin_allow_remote: true')
  assert.match(customized, /^  admin_allow_remote: true$/m)
  await copyFile(join(source, 'hookbox.exe'), executable)
  await writeFile(join(dir, 'config.example.yaml'), customized)
  const env = {
    ...process.env,
    WEBVIEW2_USER_DATA_FOLDER: join(dir, 'webview'),
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${debug} --remote-debugging-address=127.0.0.1`,
  }
  delete env.HOOKBOX_ADMIN_SHA256
  desktop = spawn(executable, [], { cwd: tmpdir(), env, windowsHide: true, stdio: 'ignore' })
  exited = once(desktop, 'exit')
  const cdp = 'http://127.0.0.1:' + debug
  await waitFor(() => fetch(cdp + '/json/version').then(r => r.ok, () => false), 'WebView2 did not initialize')
  browser = await chromium.connectOverCDP(cdp)
  const context = browser.contexts()[0]
  const page = context.pages()[0] || await context.waitForEvent('page', { timeout: 10000 })
  await page.getByRole('heading', { name: 'Вебхуки', exact: true }).waitFor({ timeout: 10000 })
  assert.equal(new URL(page.url()).origin, 'http://127.0.0.1:' + management,
    'The desktop panel must use loopback even when remote access is enabled.')
  assert.equal((await fetch(`http://127.0.0.1:${management}/api/config`)).status, 401)
  assert.equal((await fetch('http://127.0.0.1:' + hook + '/healthz').then(r => r.json())).status, 'ok')
  assert.equal(await readFile(configuration, 'utf8'), customized)
  const secondConfig = join(dir, 'second.yaml')
  await writeFile(secondConfig, sample.replace('port: 8080', 'port: ' + secondHook).replace('admin_port: 8081', 'admin_port: ' + secondManagement))
  const second = spawnSync(executable, ['--desktop-local', '--config', secondConfig], {
    env, windowsHide: true, input: '', encoding: 'utf8', timeout: 5000,
  })
  assert.ifError(second.error)
  assert.equal(second.status, 2)
  assert.match(second.stderr, /Hookbox is already running/)
  assert.equal(await fetch('http://127.0.0.1:' + secondHook + '/healthz').then(r => r.ok, () => false), false)
  closeDesktop()
  const result = await Promise.race([exited, delay(10000, undefined, { ref: false }).then(() => assert.fail('Closing the window did not stop Hookbox'))])
  assert.equal(result[0], 0)
  assert.equal(await fetch('http://127.0.0.1:' + hook + '/healthz').then(r => r.ok, () => false), false)
  console.log('Unified desktop starts and stops the local server with the configured ports.')
} finally {
  if (desktop?.exitCode === null) {
    try { closeDesktop() } catch {}
    await Promise.race([exited, delay(5000, undefined, { ref: false })])
    if (desktop.exitCode === null) desktop.kill()
    await exited
  }
  if (browser) await browser.close().catch(() => {})
  await rm(dir, { recursive: true, force: true, maxRetries: 10 })
}
