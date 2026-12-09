import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { once } from 'node:events'
import { chromium } from 'playwright'
import { parse, stringify } from 'yaml'
import {fileURLToPath} from 'node:url'

const dir = await mkdtemp(join(tmpdir(), 'hookbox-ui-'))
const file = join(dir, 'config.yaml')
const original = '# untouched comment\ngeneral: {host: 127.0.0.1, port: 18780, admin_port: 18781}\nwebhook: {}\nsecurity: {}\n'
await writeFile(file, original)
const key = 'temporary-ui-test-key'
const exe=resolve(process.argv[2]),packages=join(dir,'plugins')
const repo = fileURLToPath(new URL('../', import.meta.url))
await mkdir(packages)
for (const id of ['vsphere','powershell','python']) await cp(join(dirname(exe),'plugins',id),join(packages,id),{recursive:true})
const greeting = join(packages, 'greeting')
await mkdir(greeting)
await cp(join(repo, 'examples', 'plugins', 'greeting', 'plugin.json'), join(greeting, 'plugin.json'))
execFileSync('go', ['build', '-trimpath', '-buildmode=c-shared', '-o', join(greeting, 'plugin.wasm'), './examples/plugins/greeting'], {
  cwd: repo,
  env: { ...process.env, GOOS: 'wasip1', GOARCH: 'wasm', CGO_ENABLED: '0' },
  stdio: 'inherit',
})
const svc = spawn(exe, ['--no-gui','--config',file], {
  env: {...process.env, HOOKBOX_PLUGIN_DIR:packages, HOOKBOX_ADMIN_SHA256:createHash('sha256').update(key).digest('hex')},
  stdio: ['ignore','inherit','inherit'],
})
const address = 'http://127.0.0.1:18781'
const stopped = once(svc,'exit')
let browser
try {
  for (let i=0;i<100;i++) {
    if (svc.exitCode !== null) throw Error('Hookbox exited during startup')
    if (await fetch(address).then(r=>r.ok,()=>false)) break
    await new Promise(r=>setTimeout(r,100))
  }
  assert.equal((await fetch(address+'/api/config')).status,401)
  assert.equal((await fetch('http://127.0.0.1:18780/api/config')).status,404)
  const edge=process.platform==='win32'&&process.env['ProgramFiles(x86)']?join(process.env['ProgramFiles(x86)'],'Microsoft','Edge','Application','msedge.exe'):''
  const executablePath=process.env.CHROMIUM_EXECUTABLE || (edge&&existsSync(edge)?edge:undefined)
  const cdp=process.env.WEBVIEW2_CDP_URL
  browser=cdp ? await chromium.connectOverCDP(cdp) : await chromium.launch(executablePath?{executablePath}:{channel:'chrome'})
  const page=cdp ? browser.contexts()[0]?.pages()[0] : await browser.newPage()
  if (!page) throw Error('WebView2 test page is unavailable')
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.goto(address)
  await page.getByLabel('Токен администратора').fill(key)
  await page.getByRole('button',{name:'Подключиться'}).click()
  await page.getByRole('button',{name:'Добавить',exact:true}).click()
  await page.getByLabel('Идентификатор').fill('sample')
  await page.getByLabel('Команда и аргументы').fill('example\n--literal')
  await page.getByRole('button',{name:'Применить'}).click()
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Сохранено.',{exact:false}).waitFor()
  const source=await readFile(file,'utf8')
  assert.ok(source.includes('sample') && source.includes('--literal') && source.includes('# untouched comment'))
  const inspector=page.getByRole('complementary',{name:'Свойства записи'})
  await inspector.getByRole('heading',{name:'sample'}).waitFor()
  assert.ok((await inspector.textContent()).includes('example --literal'))
  await page.getByRole('textbox',{name:'Фильтр записей'}).fill('absent-route')
  await page.getByText('Совпадений нет').waitFor()
  await page.getByRole('button',{name:'Очистить фильтр'}).click()
  await inspector.getByRole('button',{name:'Редактировать'}).click()
  assert.equal(await page.getByLabel('Идентификатор').inputValue(),'sample')
  await page.keyboard.press('Escape')
  await page.getByRole('button',{name:'Роли'}).click()
  await page.getByRole('button',{name:'Добавить',exact:true}).click()
  await page.getByLabel('Идентификатор').fill('r')
  await page.getByRole('button',{name:'Применить'}).click()
  // Concurrent change by another administrator must survive a stale save.
  await writeFile(file, source+'\n# changed outside the panel\n')
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Configuration changed.',{exact:false}).waitFor()
  assert.ok((await readFile(file,'utf8')).includes('# changed outside the panel'))
  page.once('dialog',d=>d.accept())
  await page.getByRole('button',{name:'Загрузить серверную версию'}).click()
  await page.getByText('Изменений нет',{exact:true}).waitFor()
  await page.getByRole('button',{name:'Плагины',exact:true}).click()
  await page.getByRole('button',{name:/vSphere 8/}).click()
  await inspector.getByRole('button',{name:'Редактировать'}).click()
  await page.getByRole('button',{name:'Добавить vCenter'}).click()
  await page.getByLabel('Адрес vCenter').fill('https://vc.test')
  await page.getByLabel('Учётная запись vCenter').fill('test-user')
  await page.getByLabel('Пароль vCenter').fill('fixture-only')
  await page.getByLabel('ID подключения или версии').fill('test')
  await page.getByRole('checkbox',{name:'Включён',exact:true}).check()
  await page.getByRole('button',{name:'Применить'}).click()
  await inspector.getByText('https://vc.test',{exact:false}).waitFor()
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Сохранено.',{exact:false}).waitFor()
  const saved=await fetch(address+'/api/config',{headers:{Authorization:'Bearer '+key}}).then(r=>r.text())
  assert.ok(saved.includes('password_set') && !saved.includes('fixture-only'))
  await page.getByRole('button',{name:'Вебхуки',exact:true}).click()
  await inspector.getByRole('button',{name:'Редактировать'}).click()
  await page.getByRole('textbox',{name:'Тип действия',exact:true}).click()
  await page.getByRole('option',{name:'vSphere 8'}).click()
  await page.getByRole('textbox',{name:'vCenter',exact:true}).click()
  await page.getByRole('option',{name:'test',exact:true}).click()
  await page.getByLabel('Имя виртуальной машины').fill('test-vm')
  await page.getByRole('button',{name:'Применить'}).click()
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Сохранено.',{exact:false}).waitFor()
  const persisted=await readFile(file,'utf8')
  assert.ok(persisted.includes('test-vm') && persisted.includes('power_on') && persisted.includes('fixture-only'))
  // The example WASM module was built independently of the server binary.
  await page.getByRole('button',{name:'Плагины',exact:true}).click()
  await page.getByRole('button',{name:/Приветствие/}).click()
  await inspector.getByRole('button',{name:'Редактировать'}).click()
  await page.getByRole('checkbox',{name:'Включён',exact:true}).check()
  await page.getByRole('textbox',{name:'Приветствие',exact:true}).fill('Привет')
  await page.getByRole('button',{name:'Применить'}).click()
  await page.getByRole('button',{name:'Вебхуки',exact:true}).click()
  await inspector.getByRole('button',{name:'Редактировать'}).click()
  await page.getByRole('textbox',{name:'Тип действия',exact:true}).click()
  await page.getByRole('option',{name:'Приветствие',exact:true}).click()
  await page.getByRole('textbox',{name:'Имя',exact:true}).fill('{{ payload.name }}')
  await page.getByRole('button',{name:'Применить'}).click()
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Сохранено.',{exact:false}).waitFor()
  await page.getByRole('button',{name:'Настройки',exact:true}).click()
  const remoteAccess = page.getByRole('checkbox',{name:'Разрешить доступ к панели по сети'})
  assert.equal(await remoteAccess.isChecked(),false)
  await remoteAccess.check()
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Перезапусти Hookbox, чтобы применить настройки сервера.').waitFor()
  assert.equal(parse(await readFile(file,'utf8')).general.admin_allow_remote,true)
  assert.equal(await remoteAccess.isChecked(),true)
  await remoteAccess.uncheck()
  await page.getByLabel('Порт панели управления').fill('18789')
  await page.getByRole('button',{name:'YAML',exact:true}).click()
  const yaml = page.getByRole('textbox',{name:'config.yaml'})
  const updatedConfig = parse(await yaml.inputValue())
  assert.equal(updatedConfig.general.admin_port,18789)
  assert.equal(updatedConfig.general.admin_allow_remote,false)
  updatedConfig.general.log_level = 'warning'
  await yaml.fill(stringify(updatedConfig))
  await page.getByRole('button',{name:'Сохранить конфигурацию'}).click()
  await page.getByText('Сохранено.',{exact:true}).waitFor()
  assert.equal(parse(await readFile(file,'utf8')).general.admin_port,18789)
  assert.equal(parse(await readFile(file,'utf8')).general.admin_allow_remote,false)
  assert.equal(parse(await readFile(file,'utf8')).general.log_level,'warning')
  const auth={Authorization:'Bearer '+key}, current=await fetch(address+'/api/config',{headers:auth})
  const cfg=parse(await current.text()), hookKey='test-greeting-token'
  cfg.security={roles:{test:['sample']},users:{test:{roles:['test']}},tokens:{test:{user:'test',sha256:createHash('sha256').update(hookKey).digest('hex')}}}
  const update=await fetch(address+'/api/config',{method:'PUT',headers:{...auth,'If-Match':current.headers.get('etag')},body:stringify(cfg)})
  assert.equal(update.status,204)
  const executed=await fetch('http://127.0.0.1:18780/hooks/sample',{method:'POST',headers:{Authorization:'Bearer '+hookKey,'Content-Type':'application/json'},body:JSON.stringify({name:'Дмитрий'})})
  assert.equal(executed.status,200)
  assert.equal((await executed.json()).results[0].greeting,'Привет, Дмитрий!')
  assert.deepEqual(errors,[])
  if (!cdp) {
    const desktop = await browser.newPage()
    await desktop.addInitScript(token => {
      const bridge = new EventTarget()
      bridge.postMessage = message => {
        if (message === 'hookbox.desktop.authenticate') {
          queueMicrotask(() => bridge.dispatchEvent(new MessageEvent('message', {
            data: {type:'hookbox.desktop.authentication',token},
          })))
        }
      }
      window.chrome = {...window.chrome,webview:bridge}
    }, key)
    await desktop.goto(address)
    await desktop.getByRole('heading',{name:'Вебхуки'}).waitFor()
  }
} finally {
  if(browser) await browser.close()
  if(svc.exitCode===null) svc.kill()
  await stopped
  await rm(dir,{recursive:true,force:true})
}
