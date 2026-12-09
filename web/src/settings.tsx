import React from 'react'
import { Checkbox, NumberInput, Select, TextInput } from '@mantine/core'

type Settings = Record<string, unknown>

export function ServerSettings({ value, edit, disabled }: {
  value: Settings
  edit: (path: string[], value: unknown) => void
  disabled: boolean
}) {
  const tls = value.ssl as Settings | null | undefined
  function text(key: string, label: string, placeholder?: string) {
    const stored = value[key]
    return <TextInput label={label} placeholder={placeholder} value={typeof stored === 'string' ? stored : ''}
      onChange={event => edit([key], event.currentTarget.value || undefined)} />
  }
  function number(key: string, label: string, fallback: number, max?: number, decimal = false) {
    const stored = value[key]
    return <NumberInput label={label} placeholder={String(fallback)} value={typeof stored === 'number' ? stored : ''}
      min={decimal ? undefined : 1} max={max} allowNegative={false} allowDecimal={decimal} clampBehavior="none"
      onChange={next => { if (typeof next === 'number' || next === '') edit([key], next === '' ? undefined : next) }} />
  }
  return <div className="settings-grid">
    <fieldset disabled={disabled}>
      <legend>Подключение</legend>
      {text('host', 'Адрес прослушивания вебхуков', '127.0.0.1')}
      {number('port', 'Порт вебхуков', 8080, 65535)}
      {number('admin_port', 'Порт панели управления', 8081, 65535)}
      <Checkbox label="Разрешить доступ к панели по сети" checked={value.admin_allow_remote === true}
        onChange={event => edit(['admin_allow_remote'], event.currentTarget.checked)} />
      {text('url', 'Публичный URL вебхуков', 'https://hooks.example.com')}
      {text('admin_origin', 'Внешний origin панели', 'https://admin.example.com')}
    </fieldset>
    <fieldset disabled={disabled}>
      <legend>Хранилище и журнал</legend>
      {text('database_path', 'Путь к каталогу SQLite')}
      <Select label="Уровень журнала" placeholder="info" value={typeof value.log_level === 'string' ? value.log_level : null}
        data={['debug', 'info', 'warning', 'error', 'critical']} clearable
        onChange={level => edit(['log_level'], level ?? undefined)} />
    </fieldset>
    <fieldset disabled={disabled}>
      <legend>Лимиты вебхуков</legend>
      {number('max_body_bytes', 'Максимальный размер запроса, байт', 1048576)}
      {number('body_timeout_seconds', 'Таймаут чтения запроса, с', 30, undefined, true)}
      {number('max_concurrent_requests', 'Одновременные запросы', 8)}
    </fieldset>
    <fieldset disabled={disabled}>
      <legend>TLS</legend>
      <Checkbox label="Использовать HTTPS" checked={!!tls} onChange={event =>
        edit(['ssl'], event.currentTarget.checked ? { certfile: '', keyfile: '' } : undefined)} />
      {tls && <>
        <TextInput label="Путь к сертификату" value={String(tls.certfile ?? '')}
          onChange={event => edit(['ssl', 'certfile'], event.currentTarget.value)} />
        <TextInput label="Путь к закрытому ключу" value={String(tls.keyfile ?? '')}
          onChange={event => edit(['ssl', 'keyfile'], event.currentTarget.value)} />
      </>}
    </fieldset>
  </div>
}
