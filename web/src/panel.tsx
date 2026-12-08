import React, { useEffect, useState } from 'react'
import {ProviderSettings,PluginFields,AccountPassword,Journal,PluginCatalog,usePlugins,Plugins,loadPlugins,providerLabel} from './providers'
import { ServerSettings } from './settings'
import { Boxes, ScrollText, Webhook, ShieldCheck, Users, KeyRound, FileCode2, Server, LogOut, Plus, Search, Pencil, Trash2, Terminal, Globe2, LockKeyhole, ArrowRight, Save, X } from 'lucide-react'
import { createRoot } from 'react-dom/client'
import { Alert, Button, Checkbox, Group, MantineProvider, Modal, MultiSelect, PasswordInput, Select, Stack, Textarea, TagsInput, TextInput } from '@mantine/core'
import { parse, parseDocument, stringify } from 'yaml'
import '@mantine/core/styles.css'
import './panel.css'

type Kind = 'webhook' | 'roles' | 'users' | 'tokens' | 'plugins'
type Fields = Record<string, any>
type Model = { general?: Record<string, unknown>, plugins?: Record<string,Fields>, webhook?: Record<string, Fields>, security?: {roles?: Record<string, any>, users?: Record<string, Fields>, tokens?: Record<string, Fields>} }
type Section = Kind | 'settings' | 'yaml' | 'logs'
type DesktopBridge = EventTarget & { postMessage: (message: unknown) => void }
const desktopBridge = (window as Window & { chrome?: { webview?: DesktopBridge } }).chrome?.webview
const sections: Record<Kind, string> = {plugins:'Плагины',webhook: 'Вебхуки', roles: 'Роли', users: 'Пользователи', tokens: 'Токены'}
const newAction = () => ({templates_enabled:true,type: 'command', command: [] as string[], timeout_seconds: 30, max_output_bytes: 65536})
const newItem = (kind: Kind): any => ({plugins:{enabled:false,settings:{}},webhook: {methods: ['POST'], actions: [newAction()]}, roles: [], users: {roles: []}, tokens: {user: '', sha256: ''}}[kind])

function decode(source: string) {
  const doc = parseDocument(source)
  if (doc.errors.length) throw new Error(doc.errors[0].message)
  return doc
}
function validateItem(kind: Kind, value: any) {
  const object = (item: unknown) => !!item && typeof item === 'object' && !Array.isArray(item)
  const strings = (items: unknown) => Array.isArray(items) && items.every(s => typeof s === 'string')
  if (kind === 'roles') {
    if (!strings(value) && !(object(value)&&strings(value.webhooks||[])&&strings(value.groups||[]))) throw new Error('Роль должна содержать список идентификаторов вебхуков.')
    return
  }
  if (!object(value)) throw new Error('Запись должна быть объектом YAML.')
  if (kind === 'webhook') {
    if ((value.methods != null && !strings(value.methods)) || !Array.isArray(value.actions) ||
        value.actions.some((a: any) => !object(a) || (a.type === 'command' && !strings(a.command)))) {
      throw new Error('Проверь списки методов, действий и аргументов команды.')
    }
  } else if (value.roles != null && !strings(value.roles)) {
    throw new Error('Поле roles должно содержать список идентификаторов ролей.')
  }
}
function metadata(kind: Kind, id: string, item: any, plugins:Plugins): string {
  if(kind==='plugins')return providerLabel(id,plugins)
  if (kind === 'webhook') return (item.allowed_methods || item.methods || ['POST']).join(', ') + '   ' + (item.path || '/hooks/' + id)
  if (kind === 'roles') return (Array.isArray(item)?item:[...(item.webhooks||[]),...(item.groups||[])]).join(', ') || 'Нет доступных хуков'
  if (kind === 'tokens') return item.user || '—'
  return (item.roles || []).join(', ') || 'Без ролей'
}
function itemPath(kind: Kind, id: string) { return kind === 'webhook' || kind==='plugins' ? [kind, id] : ['security', kind, id] }
const icons = {plugins:Boxes,logs:ScrollText,webhook: Webhook, roles: ShieldCheck, users: Users, tokens: KeyRound, settings: Server, yaml: FileCode2}
const singular = {plugins:'плагин',webhook:'вебхук', roles:'роль', users:'пользователя', tokens:'токен'}
const empty = {plugins:'Плагинов пока нет',webhook:'Вебхуков пока нет', roles:'Ролей пока нет', users:'Пользователей пока нет', tokens:'Токенов пока нет'}
const counts = {plugins:'Состояние',webhook:'Действия', roles:'Доступ к вебхукам', users:'Роли', tokens:'Пользователь'}
const titleItem = {plugins:'Плагин',webhook:'Вебхук', roles:'Роль', users:'Пользователь', tokens:'Токен'}
const enabledText = (item: any) => item.enabled === false ? 'Выключен' : 'Включён'

function Brand() {
  return <div className="brand"><span className="brand-mark"><Webhook size={23} strokeWidth={2.4}/></span>Hookbox</div>
}

function Properties({kind, id, value, startEdit, startRemove}: {kind: Kind, id: string, value: any, startEdit: () => void, startRemove: () => void}) {
  const plugins=usePlugins(), summary=plugins[id]?.form?.summary
  const Icon = icons[kind]
  const links = kind === 'roles' ? (Array.isArray(value)?value:[...(value.webhooks||[]),...(value.groups||[]).map((g:string)=>'@'+g)]) : value.roles || []
  return <aside className="inspector" aria-label="Свойства записи">
    <div className="inspector-top"><Icon size={16}/><span>{titleItem[kind]}</span></div>
    <h2>{kind==='plugins'?providerLabel(id,plugins):id}</h2>
    {kind !== 'roles' && <span className={'state '+(value.enabled === false ? 'muted' : '')}><i/>{enabledText(value)}</span>}
    {kind === 'webhook' && <>
      <h3>Маршрут</h3><code className="path">{value.path || '/hooks/'+id}</code>
      <div className="method-list">{(value.allowed_methods || value.methods || ['POST']).map((method:string)=><code key={method}>{method}</code>)}</div>
      <h3>Действия <small>{value.actions.length}</small></h3>
      <ol className="action-list">{value.actions.map((action:Fields,i:number)=>{
        const command = action.type === 'command', I = command ? Terminal : Globe2
        return <li key={i}><I size={16}/><div><b>{command?'Команда':action.type==='plugin'?providerLabel(action.plugin,plugins):'HTTP-запрос'}</b><code>{command ? (action.command || []).join(' ') : action.type==='plugin'?(action.settings?.[plugins[action.plugin]?.form?.action_summary||'']||''): (action.method || 'POST')+' '+(action.url || '')}</code></div></li>
      })}</ol>
    </>}
    {kind==='plugins'&&summary&&<><h3>{summary.label}</h3>{(Array.isArray(value.settings?.[summary.collection])?value.settings[summary.collection]:[]).filter((x:Fields)=>x&&typeof x==='object').map((x:Fields)=><p className="path" key={x.id}>{x.name||x.id} · {x[summary.detail]}</p>)}</>}
    {kind !== 'webhook' && kind!=='plugins' && <><h3>{counts[kind]}</h3>{kind==='tokens' ? <code className="path">{value.user}</code> : <p className="path">{links.join(', ') || 'Не назначены'}</p>}</>}
    <div className="inspector-actions"><button className="secondary" onClick={startEdit}><Pencil size={14}/>Редактировать</button>
      <button className="icon-button danger" aria-label={'Удалить '+id} title="Удалить" onClick={startRemove}><Trash2 size={15}/></button></div>
  </aside>
}

function ActionForm({value, providers, onChange}: {providers:Fields, value: Fields, onChange: (v: Fields) => void}) {
  const plugins=usePlugins()
  const field = (k: string, v: any) => { const next = {...value}; if (v === undefined) delete next[k]; else next[k] = v; onChange(next) }
  return <Stack gap="sm">
    <Select label="Тип действия" value={value.type==='plugin'?value.plugin:value.type} allowDeselect={false} data={[{value:'command',label:'Команда'},{value:'http',label:'HTTP'},...Object.values(plugins).map(m=>({value:m.id,label:m.name}))]}
      onChange={v => v && onChange(v === 'command' ? newAction() : v==='http'?{type:'http', url:'', method:'POST', forward_payload:true,templates_enabled:true}:{type:'plugin',plugin:v,enabled:true,templates_enabled:true,settings:structuredClone(plugins[v]?.default_action||{})})}/>
    <Checkbox label="Подставлять значения из входящего JSON" checked={!!value.templates_enabled} onChange={e=>field('templates_enabled',e.target.checked)}/>
    {value.type==='plugin'?<PluginFields value={value} providers={providers} change={onChange}/>:value.type === 'command' ? <>
      <Textarea label="Команда и аргументы" description="Исполняемый файл на первой строке, затем по одному аргументу на строку." autosize minRows={2}
        value={(value.command || []).join('\n')} onChange={e => field('command', e.target.value.split('\n'))}/>
      <TextInput label="Рабочий каталог" value={value.cwd || ''} onChange={e => field('cwd', e.target.value || undefined)}/>
      <Checkbox label="Передавать JSON в stdin" checked={value.stdin_from_payload !== false} onChange={e => field('stdin_from_payload', e.target.checked)}/>
    </> : <>
      <TextInput label="URL" value={value.url || ''} onChange={e => field('url', e.target.value)}/>
      <Select label="Метод" data={['GET','POST','PUT','PATCH','DELETE']} value={value.method || 'POST'} allowDeselect={false} onChange={v => field('method',v)}/>
      <Checkbox label="Пересылать входящий JSON" checked={!!value.forward_payload} onChange={e => field('forward_payload', e.target.checked)}/>
    </>}
    <Group grow align="start">
      <TextInput type="number" label="Таймаут, с" value={value.timeout_seconds ?? 30} onChange={e => field('timeout_seconds', Number(e.target.value))}/>
      <TextInput type="number" label="Лимит вывода, байт" value={value.max_output_bytes ?? 65536} onChange={e => field('max_output_bytes', Number(e.target.value))}/>
    </Group>
  </Stack>
}

function Editor({kind, id, model, initial, headers, close, apply}: {headers:Record<string,string>, kind: Kind, id: string | null, model: Model, initial: any, close: () => void, apply: (id:string, item:any) => void}) {
  const [name, setName] = useState(id || '')
  const [v, set] = useState<any>(() => structuredClone(initial))
  const [raw, setRaw] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [generated, setGenerated] = useState('')
  const roles = Object.keys(model.security?.roles || {})
  const groups:string[]=Array.from(new Set(Object.values(model.webhook||{}).flatMap(h=>h.groups||[])))
  const users = Object.keys(model.security?.users || {})
  const setField = (k: string, value: any) => {
    const next = {...v}
    if (value === undefined) delete next[k]; else next[k] = value
    set(next)
  }
  function editActions(i: number, replace: Fields | null, move = 0) {
    const rows = [...v.actions]
    if (move) [rows[i], rows[i+move]] = [rows[i+move], rows[i]]
    else if (replace) rows[i] = replace
    else rows.splice(i, 1)
    setField('actions', rows)
  }
  async function generate() {
    try {
      const buf = crypto.getRandomValues(new Uint8Array(32))
      const token = Array.from(buf, x => x.toString(16).padStart(2,'0')).join('')
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(token))
      setField('sha256', Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2,'0')).join(''))
      setGenerated(token)
    } catch { setError('Для генерации токена открой панель через HTTPS или localhost.') }
  }
  return <Modal opened onClose={close} size="lg" title={id ? 'Редактирование · ' + id : 'Новая запись'} centered>
    <form onSubmit={e => { e.preventDefault(); try { apply(name, raw === null ? v : parse(raw)) } catch (err) { setError(String(err)) } }}>
    <Stack>
      <TextInput label="Идентификатор" required disabled={id !== null} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]*" value={name} onChange={e => setName(e.target.value)}/>
      {raw !== null ? <Textarea label="YAML записи" className="mono" autosize minRows={9} value={raw} onChange={e => setRaw(e.target.value)}/> : <>
        {kind==='plugins' && <ProviderSettings id={name} value={v} headers={headers} change={set}/>}
        {kind === 'webhook' && <>
          <TagsInput label="Группы вебхука" data={groups} value={v.groups||[]} onChange={x=>setField('groups',x)}/>
          <TextInput label="Путь" placeholder={'/hooks/' + (name || 'id')} value={v.path || ''} onChange={e => setField('path',e.target.value || undefined)}/>
          <MultiSelect label="Методы" data={['POST','PUT','PATCH']} value={v.allowed_methods || v.methods || ['POST']} onChange={x => setField(v.allowed_methods?'allowed_methods':'methods',x)}/>
          <Checkbox label="Возвращать вывод клиенту" checked={!!v.expose_output} onChange={e => setField('expose_output',e.target.checked)}/>
          {(v.actions || []).map((a: Fields, i: number) => <section className="action" key={i}>
            <Group justify="space-between"><b>Действие {i+1}</b><Group gap={4}>
              <Button variant="subtle" size="compact-xs" aria-label="Переместить выше" disabled={!i} onClick={() => editActions(i,null,-1)}>↑</Button>
              <Button variant="subtle" size="compact-xs" aria-label="Переместить ниже" disabled={i===v.actions.length-1} onClick={() => editActions(i,null,1)}>↓</Button>
              <Button variant="subtle" color="red" size="compact-xs" onClick={() => editActions(i,null)}>Удалить</Button>
            </Group></Group><ActionForm providers={model.plugins||{}} value={a} onChange={x => editActions(i,x)}/></section>)}
          <Button variant="light" onClick={() => setField('actions',[...(v.actions||[]),newAction()])}>Добавить действие</Button>
        </>}
        {kind === 'roles' && <><MultiSelect label="Разрешённые вебхуки" data={['*',...Object.keys(model.webhook || {})]} value={Array.isArray(v)?v:v.webhooks||[]} onChange={x=>set(Array.isArray(v)?x:{...v,webhooks:x})}/><MultiSelect label="Разрешённые группы" data={groups} value={v.groups||[]} onChange={x=>set({webhooks:Array.isArray(v)?v:v.webhooks||[],groups:x})}/></>}
        {kind === 'users' && <MultiSelect label="Роли" data={roles} value={v.roles || []} onChange={x => setField('roles',x)}/>}
        {kind === 'tokens' && <>
          <Select label="Пользователь" data={users} value={v.user} onChange={x => set({...v, user:x, roles:undefined})}/>
          <Checkbox label="Наследовать роли пользователя" checked={v.roles == null} onChange={e => setField('roles',e.target.checked ? undefined : [])}/>
          {v.roles != null && <MultiSelect label="Роли токена" data={model.security?.users?.[v.user]?.roles || []} value={v.roles} onChange={x => setField('roles',x)}/>}
          <TextInput label="SHA-256 токена" value={v.sha256 || ''} onChange={e => setField('sha256',e.target.value)}/>
          <Button variant="light" onClick={generate}>Сгенерировать токен</Button>
          {generated && <TextInput label="Скопируй токен до закрытия окна" readOnly value={generated} onFocus={e => e.target.select()}/>}
        </>}
        {kind !== 'roles' && <Checkbox label="Включён" checked={v.enabled !== false} onChange={e => setField('enabled',e.target.checked)}/>}
      </>}
      {error && <Alert color="red">{error}</Alert>}
      <Group justify="space-between"><Button variant="subtle" onClick={() => {
        try { if (raw === null) setRaw(stringify(v)); else { set(parse(raw)); setRaw(null) } } catch(err){setError(String(err))}
      }}>{raw === null ? 'Все поля в YAML' : 'Форма'}</Button><Button type="submit">Применить</Button></Group>
    </Stack></form>
  </Modal>
}

async function readAdminConfig(headers: Record<string, string>) {
  const response = await fetch('/api/config', {headers, cache: 'no-store'})
  if (!response.ok) throw new Error(response.status === 401 ? 'Неверный токен администратора' : await response.text())
  return {
    source: await response.text(),
    etag: response.headers.get('ETag') || '',
    restart: response.headers.get('X-Hookbox-Restart-Required') === 'true',
    sqlite: response.headers.get('X-Hookbox-Catalog') === 'sqlite',
    plugins: await loadPlugins(headers),
  }
}

function isCatalog(section: Section): section is Kind {
  return section !== 'settings' && section !== 'yaml' && section !== 'logs'
}

function copyGeneral(from: ReturnType<typeof decode>, into: ReturnType<typeof decode>) {
  if (from.has('general')) into.set('general', from.get('general', true))
  else into.delete('general')
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  if (value && typeof value === 'object') {
    return '{' + Object.entries(value).sort(([a],[b]) => a.localeCompare(b)).map(([k,v]) => JSON.stringify(k) + ':' + canonical(v)).join(',') + '}'
  }
  return JSON.stringify(value) ?? 'null'
}

function requiresSeparateSave(source: string, saved: string) {
  const { general, ...catalog } = decode(source).toJS()
  const { general: savedGeneral, ...savedCatalog } = decode(saved).toJS()
  return canonical(general) !== canonical(savedGeneral) && canonical(catalog) !== canonical(savedCatalog)
}

function Panel() {
  const [plugins,setPlugins]=useState<Plugins>({})
  const [key, setKey] = useState(''), [source, setSource] = useState(''), [saved, setSaved] = useState(''), [etag, setTag] = useState('')
  const [loginMode,setLoginMode]=useState<'token'|'password'>('token'),[csrf,setCSRF]=useState('')
  const headers:Record<string,string>=csrf?{'X-CSRF-Token':csrf}:{Authorization:'Bearer '+key}
  const [section, setSection] = useState<Section>('webhook'), [edit, setEdit] = useState<{id:string|null}|null>(null)
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false), [remove, setRemove] = useState<string|null>(null)
  const [conflict, setConflict] = useState(false)
  const [query, setQuery] = useState(''), [chosen, setChosen] = useState('')
  const [restartRequired, setRestartRequired] = useState(false), [sqlite, setSQLite] = useState(false)
  const dirty = source !== saved
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if (dirty) e.preventDefault() }
    window.addEventListener('beforeunload',warn)
    desktopBridge?.postMessage({type: 'hookbox.desktop.unsaved', dirty})
    return () => window.removeEventListener('beforeunload',warn)
  },[dirty])
  function applyLoaded(data: Awaited<ReturnType<typeof readAdminConfig>>, draft = data.source) {
    setPlugins(data.plugins)
    setSource(draft)
    setSaved(data.source)
    setTag(data.etag)
    setRestartRequired(data.restart)
    setSQLite(data.sqlite)
    setConflict(false)
  }
  useEffect(() => {
    let active = true
    async function receive(event: Event) {
      const message = (event as MessageEvent).data
      if (!active || message?.type !== 'hookbox.desktop.authentication' ||
          typeof message.token !== 'string' || !message.token) return
      try {
        const data = await readAdminConfig({Authorization: 'Bearer ' + message.token})
        if (!active) return
        setKey(message.token)
        applyLoaded(data)
      } catch { /* The sign-in form remains available. */ }
    }
    async function resume() {
      try {
        const session = await fetch('/api/session', {cache: 'no-store'})
        if (session.ok && active) {
          const { csrf_token } = await session.json()
          const data = await readAdminConfig({'X-CSRF-Token': csrf_token})
          if (!active) return
          setCSRF(csrf_token)
          setLoginMode('password')
          applyLoaded(data)
          return
        }
      } catch { /* The sign-in form remains available. */ }
      if (active && desktopBridge) {
        desktopBridge.addEventListener('message', receive)
        desktopBridge.postMessage('hookbox.desktop.authenticate')
      }
    }
    void resume()
    return () => {
      active = false
      desktopBridge?.removeEventListener('message', receive)
    }
  }, [])
  async function load(signIn=false) {
    setBusy(true); setError('')
    try {
      let auth=headers;if(signIn&&loginMode==='password'){const login=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:'admin',password:key})});if(!login.ok)throw Error(login.status===404?'Пароль доступен для каталога SQLite':login.status===429?'Слишком много попыток входа':'Не удалось войти');const session=await login.json();setCSRF(session.csrf_token);setKey('');auth={'X-CSRF-Token':session.csrf_token}}
      applyLoaded(await readAdminConfig(auth))
      setNotice('')
      return true
    } catch(err) { setError(String(err));return false } finally { setBusy(false) }
  }
  async function save(part?: 'general' | 'catalog') {
    setBusy(true); setError(''); setNotice('')
    try {
      let body = source
      if (part) {
        const into = decode(part === 'general' ? saved : source)
        copyGeneral(decode(part === 'general' ? source : saved), into)
        body = into.toString()
      }
      const r = await fetch('/api/config',{method:'PUT',headers:{...headers,'If-Match':etag,'Content-Type':'text/plain;charset=utf-8'},body})
      if (!r.ok) { if(r.status===412) setConflict(true); throw new Error(await r.text()) }
      const data = await readAdminConfig(headers)
      let draft = data.source
      if (part) {
        const into = decode(part === 'general' ? source : data.source)
        copyGeneral(decode(part === 'general' ? data.source : source), into)
        draft = into.toString()
      }
      applyLoaded(data, draft)
      setNotice(part === 'general' ? 'Настройки сервера сохранены.' : part === 'catalog' ? 'Каталог сохранён.' : 'Сохранено.')
    } catch(err) { setError(String(err)) } finally { setBusy(false) }
  }
  if (!etag) return <main className="signin">
    <div className="signin-top"><Brand/></div>
    <form className="signin-form" onSubmit={e=>{e.preventDefault();load(true)}}>
      <span className="login-symbol"><LockKeyhole size={24}/></span>
      <h1>Подключение к серверу</h1>
      <div className="login-host"><Server size={15}/><code>{location.host}</code></div>
      <Select label="Способ входа" value={loginMode} data={[{value:'token',label:'Токен'},{value:'password',label:'Пароль администратора'}]} allowDeselect={false} onChange={v=>{setLoginMode(v as typeof loginMode);setKey('');setCSRF('')}}/><PasswordInput label={loginMode==='token'?'Токен администратора':'Пароль администратора'} autoFocus required value={key} onChange={e=>setKey(e.target.value)} autoComplete="off"/>
      {error && <Alert color="red" role="alert">{error}</Alert>}
      <Button type="submit" loading={busy} rightSection={<ArrowRight size={16}/>}>Подключиться</Button>
    </form></main>
  let model: Model = {}, parseError = '', separateSave = false
  try {
    const candidate = decode(source).toJS() || {}
    if (candidate.general != null && (typeof candidate.general !== 'object' || Array.isArray(candidate.general))) {
      throw new Error('Раздел general должен содержать объект YAML.')
    }
    for (const k of Object.keys(sections) as Kind[]) {
      const entries = k==='plugins'?candidate.plugins:k === 'webhook' ? candidate.webhook : candidate.security?.[k]
      for (const v of Object.values(entries || {})) validateItem(k, v)
    }
    model = candidate
    separateSave = sqlite && dirty && requiresSeparateSave(source, saved)
  } catch(err){parseError = String(err)}
  const items: Record<string,any> = section === 'webhook' ? model.webhook || {} : section==='plugins'?Object.fromEntries(Object.keys({...plugins,...model.plugins}).map(k=>[k,model.plugins?.[k]||{enabled:false,settings:structuredClone(plugins[k]?.default_settings||{})}])):isCatalog(section) ? model.security?.[section] || {} : {}
  function apply(id: string, value: any) {
    if (!isCatalog(section)) return
    if (!edit?.id && Object.hasOwn(items,id)) throw new Error('Такой идентификатор уже существует')
    validateItem(section,value)
    const d = decode(source); d.setIn(itemPath(section,id), value); setSource(d.toString()); setChosen(id); setQuery(''); setEdit(null); setNotice('')
  }
  function editSetting(path: string[], value: unknown) {
    try {
      const doc = decode(source)
      const keys = ['general', ...path]
      if (value === undefined) doc.deleteIn(keys)
      else {
        if (doc.get('general') == null) doc.set('general', {})
        doc.setIn(keys, value)
      }
      setSource(doc.toString())
      setNotice('')
    } catch (error) {
      setError(String(error))
    }
  }
  const matches = !isCatalog(section) ? [] : Object.entries(items).filter(([id,item]) =>
    (id+' '+metadata(section,id,item,plugins)).toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  const selected = matches.find(([id])=>id===chosen) || matches[0]
  const nav = (id: Section, label:string) => { const I=icons[id]; return <button key={id} aria-current={section===id?'page':undefined}
    onClick={()=>{setSection(id);setEdit(null);setRemove(null);setQuery('');setChosen('')}}><I size={17}/>{label}</button> }
  return <PluginCatalog.Provider value={plugins}><div className="shell"><aside className="rail"><Brand/><nav aria-label="Основная навигация">
    {nav('webhook',sections.webhook)}{nav('plugins',sections.plugins)}<div className="nav-label">Доступ</div>
    {nav('roles',sections.roles)}{nav('users',sections.users)}{nav('tokens',sections.tokens)}
    <div className="nav-label">Сервер</div>{nav('settings','Настройки')}{nav('yaml','YAML')}{nav('logs','Журнал')}
  </nav><div className="connection"><Server size={17}/><div><small>Подключено</small><code>{location.host}</code></div>
    <button aria-label="Выйти" title="Выйти" onClick={()=>{if(!dirty || window.confirm('Выйти и потерять несохранённые изменения?')) {
      if(csrf)void fetch('/api/logout',{method:'POST',headers});setCSRF('');setKey('');setTag('');setSaved('');setSource('');setError('');setNotice('');setSection('webhook');setQuery('');setChosen('');setConflict(false);setEdit(null);setRemove(null)
    }}}><LogOut size={15}/></button></div></aside>
    <main className="work"><header className="page-head"><div><h1>{section==='settings'?'Настройки сервера':section==='yaml'?'Конфигурация YAML':section==='logs'?'Журнал':sections[section]}</h1>
      {isCatalog(section) && <span className="count">{Object.keys(items).length}</span>}</div>
      {isCatalog(section) && section!=='plugins' && Object.keys(items).length>0 && <Button size="sm" leftSection={<Plus size={15}/>} disabled={!!parseError} onClick={()=>setEdit({id:null})}>Добавить</Button>}</header>
    {(error || parseError) && <Alert color="red" mb="md" role="alert">{error || parseError}{conflict && <Button variant="subtle" onClick={()=>{if(window.confirm('Загрузить серверную версию и потерять локальные правки?'))load()}}>Загрузить серверную версию</Button>}</Alert>}
    {notice && <Alert color="teal" mb="md" role="status">{notice}</Alert>}
    {restartRequired && <Alert color="orange" mb="md" role="status">Перезапусти Hookbox, чтобы применить настройки сервера.</Alert>}
    {separateSave && <Alert color="blue" mb="md">В режиме SQLite настройки сервера и каталог сохраняются отдельно.</Alert>}
    {section==='logs'?<Journal headers={headers}/>:section==='yaml' ?
      <Textarea className="mono yaml-source" label={sqlite ? 'Настройки и каталог в YAML' : 'config.yaml'} autosize minRows={18} value={source} onChange={e=>{setSource(e.target.value);setNotice('')}}/> :
      section==='settings' ? <>
        <ServerSettings value={model.general || {}} edit={editSetting} disabled={busy || !!parseError}/>
        {csrf&&<AccountPassword headers={headers} changed={()=>{setCSRF('');setKey('');setTag('');setSaved('');setSource('');setNotice('');setError('Пароль обновлён. Войди с новым паролем.')}}/>}
      </> : <>
      {Object.keys(items).length ? <div className="split"><section className="catalog">
        <div className="filter"><Search size={16}/><input aria-label="Фильтр записей" placeholder={section==='webhook'?'Поиск по имени или маршруту':'Поиск по записям'} value={query} onChange={e=>setQuery(e.target.value)}/>
          {query && <button className="icon-button" aria-label="Очистить фильтр" onClick={()=>setQuery('')}><X size={14}/></button>}</div>
        <div className="column-label"><span>Имя</span><span>{section==='webhook'?'Метод':counts[section]}</span></div>
        {matches.map(([id,item])=><button key={id} className={'record '+(selected?.[0]===id?'active':'')} aria-pressed={selected?.[0]===id}
          onClick={()=>setChosen(id)} onDoubleClick={()=>setEdit({id})}>
          <span><b>{section==='plugins'?providerLabel(id,plugins):id}{section!=='roles' && item.enabled===false && <em className="disabled-label">Выключен</em>}</b>{section==='webhook' && <code>{item.path || '/hooks/'+id}</code>}</span>
          <small>{section==='webhook'?(item.allowed_methods||item.methods||['POST']).join(' · '):metadata(section,id,item,plugins)}</small></button>)}
        {!matches.length && <div className="no-match">Совпадений нет</div>}
      </section>{selected && <Properties kind={section} id={selected[0]} value={selected[1]} startEdit={()=>setEdit({id:selected[0]})} startRemove={()=>setRemove(selected[0])}/>}</div> :
      <div className="empty"><span className="empty-icon">{React.createElement(icons[section],{size:28})}</span><h2>{empty[section]}</h2>
      {section==='webhook' && <p>Укажи маршрут и действия для первого входящего запроса.</p>}
      {section==='plugins'?<p>Установи пакет в папку plugins на сервере и перезапусти Hookbox.</p>:<Button leftSection={<Plus size={15}/>} disabled={!!parseError} onClick={()=>setEdit({id:null})} aria-label="Добавить">Создать {singular[section]}</Button>}</div>}
      {edit && <Editor key={section+(edit.id||'')} headers={headers} kind={section} id={edit.id} model={model} initial={edit.id ? items[edit.id] : newItem(section)} close={()=>setEdit(null)} apply={apply}/>}
      <Modal opened={remove!==null} onClose={()=>setRemove(null)} title={'Удалить '+remove+'?'} centered><Group justify="end"><Button variant="default" onClick={()=>setRemove(null)}>Отмена</Button><Button color="red" onClick={()=>{if(remove){const d=decode(source);d.deleteIn(itemPath(section,remove));setSource(d.toString());setRemove(null);setNotice('')}}}>Удалить</Button></Group></Modal>
    </>}
    <footer className="savebar"><span className={dirty?'changed':''}><i/>{dirty?'Есть несохранённые изменения':'Изменений нет'}</span>
      {separateSave ? <Group gap="xs">
        <button className="secondary" disabled={busy} onClick={()=>save('catalog')}><Save size={14}/>Сохранить каталог</button>
        <button className="secondary" disabled={busy} onClick={()=>save('general')}><Save size={14}/>Сохранить настройки сервера</button>
      </Group> : <button className="secondary" disabled={!dirty || busy || !!parseError} onClick={()=>save()}><Save size={14}/>Сохранить конфигурацию</button>}</footer>
  </main></div></PluginCatalog.Provider>
}

createRoot(document.getElementById('root')!).render(<MantineProvider theme={{primaryColor:'indigo',defaultRadius:'sm',fontFamily:'Segoe UI, Inter, system-ui, sans-serif'}}><Panel/></MantineProvider>)
