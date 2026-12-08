import React, {useContext, useEffect, useState} from 'react'
import {Alert,Button,Checkbox,Group,PasswordInput,Select,Stack,Textarea,TextInput} from '@mantine/core'
export type Fields = Record<string,any>
type Change = (value:Fields)=>void
type AuthHeaders = Record<string,string>
type Field = {key:string,label:string,type:string,required?:boolean,default?:any,placeholder?:string,options?:{value:string,label:string}[],from?:string,fields?:Field[],add?:string,discovery?:boolean,when?:{key:string,value:string,default?:string}}
export type Descriptor = {id:string,name:string,default_action?:Fields,default_settings?:Fields,can_discover?:boolean,form?:{settings?:Field[],action?:Field[],summary?:{label:string,collection:string,detail:string},action_summary?:string}}
export type Plugins = Record<string,Descriptor>
export const PluginCatalog=React.createContext<Plugins>({})
export const usePlugins=()=>useContext(PluginCatalog)
export function providerLabel(id:string,plugins:Plugins){return plugins[id]?.name||id}
export async function loadPlugins(headers:AuthHeaders):Promise<Plugins>{
 const r=await fetch('/api/plugins',{headers,cache:'no-store'});if(!r.ok)throw Error('Не удалось загрузить список установленных плагинов')
 const rows:Descriptor[]=await r.json();return Object.fromEntries(rows.map(m=>[m.id,m]))
}
function ObjectInput({value,change}:{value:Fields,change:Change}){
 const [draft,setDraft]=useState(()=>JSON.stringify(value,null,2))
 return <Textarea label="Настройки JSON" autosize minRows={4} value={draft} onChange={e=>{const input=e.currentTarget;setDraft(input.value);try{const v=JSON.parse(input.value);if(!v||typeof v!=='object'||Array.isArray(v))throw Error();input.setCustomValidity('');change(v)}catch{input.setCustomValidity('Введи объект JSON')}}}/>
}
function visible(f:Field,data:Fields){return !f.when||(data[f.when.key]??f.when.default)===f.when.value}
function FormFields({fields,data,change,settings,id,headers}:{fields:Field[],data:Fields,change:Change,settings:Fields,id:string,headers?:AuthHeaders}){
 const [candidates,setCandidates]=useState<Fields[]>([]),[notice,setNotice]=useState('')
 const set=(f:Field,v:any)=>{const next={...data};if(v===undefined)delete next[f.key];else next[f.key]=v;for(const other of fields.filter(other=>other.when?.key===f.key)){if(!visible(other,next))delete next[other.key];else if(next[other.key]===undefined&&other.default!==undefined)next[other.key]=other.default}change(next)}
 async function discover(){try{const r=await fetch('/api/plugins/'+encodeURIComponent(id)+'/discover',{headers});if(!r.ok)throw Error();const {versions}=await r.json();setCandidates(versions);setNotice(versions.length?'':'Версии не найдены.')}catch{setNotice('Не удалось получить список версий.')}}
 return <Stack gap="sm">{fields.filter(f=>visible(f,data)).map(f=>{
 const v=data[f.key]??f.default,common={label:f.label,required:f.required,placeholder:f.placeholder}
 switch(f.type){
 case 'list':{const rows:Fields[]=Array.isArray(v)?v:[];return <Stack key={f.key}>{rows.map((row,i)=><section key={i} className="action"><Group justify="space-between"><b>{row.name||row.id||f.label}</b><Button color="red" variant="subtle" onClick={()=>set(f,rows.filter((_,n)=>n!==i))}>Удалить</Button></Group><FormFields fields={f.fields||[]} data={row} settings={settings} id={id} change={x=>set(f,rows.map((r,n)=>i===n?x:r))}/></section>)}
 <Group><Button variant="light" onClick={()=>set(f,[...rows,{}])}>{f.add||'Добавить'}</Button>{f.discovery&&headers&&<Button variant="default" onClick={discover}>Найти на сервере</Button>}</Group>
 {f.discovery&&candidates.map(c=><Button key={c.executable} variant="subtle" disabled={rows.some(x=>x.executable===c.executable)} onClick={()=>{let n=1;while(rows.some(x=>x.id===id+'-'+n))n++;set(f,[...rows,{...c,id:id+'-'+n}])}}>{c.executable}</Button>)}</Stack>}
 case 'boolean':return <Checkbox key={f.key} label={f.label} checked={!!v} onChange={e=>set(f,e.target.checked)}/>
 case 'select':return <Select key={f.key} {...common} allowDeselect={false} value={v??null} data={f.from?(Array.isArray(settings[f.from])?settings[f.from]:[]).filter((r:Fields)=>typeof r?.id==='string').map((r:Fields)=>({value:r.id,label:r.name||r.id})):f.options||[]} onChange={v=>set(f,v)}/>
 case 'password':return <PasswordInput key={f.key} {...common} autoComplete="new-password" required={f.required&&!data[f.key+'_set']} placeholder={data[f.key+'_set']?'Пароль сохранён':f.placeholder} value={v||''} onChange={e=>set(f,e.target.value||undefined)}/>
 case 'lines':return <Textarea key={f.key} {...common} value={(Array.isArray(v)?v:[]).join('\n')} onChange={e=>set(f,e.target.value?e.target.value.split('\n'):[])}/>
 default:return <TextInput key={f.key} {...common} value={v??''} onChange={e=>set(f,e.target.value||((f.default===''||f.required)?'':undefined))}/>
 }
 })}{notice&&<Alert>{notice}</Alert>}</Stack>
}
export function ProviderSettings({id,value,change,headers}:{id:string,value:Fields,change:Change,headers:AuthHeaders}){
 const m=usePlugins()[id],settings=value.settings||{},set=(v:Fields)=>change({...value,settings:v})
 if(!m)return <Alert>Пакет плагина отсутствует в каталоге сервера.</Alert>
 return m.form?.settings?<FormFields fields={m.form.settings} data={settings} settings={settings} id={id} headers={headers} change={set}/>:<ObjectInput value={settings} change={set}/>
}
export function PluginFields({value,providers,change}:{value:Fields,providers:Fields,change:Change}){
 const id=value.plugin,m=usePlugins()[id],detail=value.settings||{},set=(v:Fields)=>change({...value,settings:v})
 return <Stack><Checkbox label="Действие включено" checked={value.enabled!==false} onChange={e=>change({...value,enabled:e.target.checked})}/>{m?.form?.action?<FormFields fields={m.form.action} data={detail} settings={providers[id]?.settings||{}} id={id} change={set}/>:<ObjectInput value={detail} change={set}/>}</Stack>
}
export function AccountPassword({headers,changed}:{headers:AuthHeaders,changed:()=>void}){
 const [open,setOpen]=useState(false),[old,setOld]=useState(''),[password,setPassword]=useState(''),[error,setError]=useState('')
 async function save(){try{const r=await fetch('/api/password',{method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify({current_password:old,new_password:password})});if(!r.ok)throw Error(r.status===401?'Неверный текущий пароль':'Не удалось изменить пароль');changed()}catch(e){setError(String(e))}}
 return open?<form onSubmit={e=>{e.preventDefault();void save()}}><Stack><PasswordInput label="Текущий пароль" autoComplete="current-password" required value={old} onChange={e=>setOld(e.target.value)}/><PasswordInput label="Новый пароль" autoComplete="new-password" required minLength={12} maxLength={1024} value={password} onChange={e=>setPassword(e.target.value)}/>{error&&<Alert color="red">{error}</Alert>}<Group><Button type="submit">Сохранить пароль</Button><Button variant="default" onClick={()=>{setOpen(false);setOld('');setPassword('');setError('')}}>Отмена</Button></Group></Stack></form>:<Button mt="md" variant="default" onClick={()=>setOpen(true)}>Изменить пароль администратора</Button>
}
export function Journal({headers}:{headers:AuthHeaders}){
 const [rows,setRows]=useState<Fields[]>([]),[error,setError]=useState('')
 async function load(){try{const r=await fetch('/api/logs?limit=200',{headers,cache:'no-store'});if(!r.ok)throw Error('Не удалось загрузить журнал');setRows((await r.json()).entries);setError('')}catch(e){setError(String(e))}}
 useEffect(()=>{void load()},[])
 return <Stack><Group><Button variant="default" onClick={load}>Обновить</Button></Group>{error&&<Alert color="red">{error}</Alert>}{rows.length?<div className="catalog">{rows.slice().reverse().map(v=><div className="record" key={v.id}><span><b>{v.message}</b><code>{new Date(v.timestamp).toLocaleString()}</code></span><small>{v.level}</small></div>)}</div>:<p>Журнал пуст.</p>}</Stack>
}
