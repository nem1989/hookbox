/* Hookbox administration. No build step or external browser dependencies. */
"use strict";

const HookboxForms = (() => {
  // HTML pattern uses the Unicode v flag; literal hyphens in classes need escaping.
  const namePattern = "[A-Za-z0-9][A-Za-z0-9_.\\-]*";
  function hasTemplate(value) { return typeof value === "string" && /\{[{%#]/.test(value); }
  function names(value) {
    const result = value.split(",").map(item => item.trim()).filter(Boolean);
    if (new Set(result).size !== result.length) throw new Error("Имя группы не должно повторяться.");
    if (result.some(item => !/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(item))) throw new Error("В именах групп разрешены латинские буквы, цифры, точка, дефис и подчёркивание. Первый символ — буква или цифра.");
    return result;
  }
  function pairs(value) {
    const result = [];
    const seen = new Set();
    for (const line of value.split(/\r?\n/)) {
      if (!line.trim()) continue;
      let separator = -1;
      let inTemplate = false;
      let quote = "";
      for (let index = 0; index < line.length; index++) {
        if (!inTemplate && line.slice(index, index + 2) === "{{") { inTemplate = true; index++; continue; }
        if (inTemplate && quote) { if (line[index] === quote && line[index - 1] !== "\\") quote = ""; continue; }
        if (inTemplate && ["'", '"'].includes(line[index])) { quote = line[index]; continue; }
        if (inTemplate && line.slice(index, index + 2) === "}}") { inTemplate = false; index++; continue; }
        if (!inTemplate && line[index] === "=") { separator = index; break; }
      }
      if (separator < 0) separator = line.indexOf("=");
      if (separator < 1) throw new Error("Укажите каждое значение в формате ИМЯ=значение, по одному на строке.");
      const key = line.slice(0, separator).trim();
      if (!key || seen.has(key)) throw new Error("Имена в списке параметров должны быть непустыми и уникальными.");
      seen.add(key);
      result.push([key, line.slice(separator + 1)]);
    }
    return Object.fromEntries(result);
  }
  function formatPairs(value) { return Object.entries(value || {}).map(([key, item]) => key + "=" + item).join("\n"); }
  function environment(value, mode = "pairs") {
    if (mode === "pairs") return pairs(value);
    let result;
    try { result = JSON.parse(value); } catch { throw new Error("Переменные окружения: укажите корректный JSON-объект."); }
    if (!result || Array.isArray(result) || typeof result !== "object" || Object.values(result).some(item => typeof item !== "string")) throw new Error("Значения переменных окружения в JSON-объекте должны быть строками.");
    return result;
  }
  function positive(value, label, integer = false) {
    const number = Number(value);
    if (!Number.isFinite(number) || number <= 0 || (integer && !Number.isSafeInteger(number))) throw new Error(label + ": укажите положительное " + (integer ? "целое число." : "число."));
    return number;
  }
  function parameters(rows = []) {
    const seen = new Set();
    return rows.map(row => {
      const name = row.name.trim();
      if (!hasTemplate(name) && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) throw new Error("Имя параметра PowerShell: используйте латинские буквы, цифры и подчёркивание, без начального дефиса.");
      if (seen.has(name.toLowerCase())) throw new Error("Имена параметров PowerShell не должны повторяться, в том числе с другим регистром.");
      if (typeof row.value !== "string" || row.value.includes("\u0000")) throw new Error("Значение параметра должно быть строкой без NUL.");
      seen.add(name.toLowerCase());
      return { name, value: row.value };
    });
  }
  function interpreterPlugin(draft, language) {
    const seen = new Set();
    const versions = draft.versions.map(row => {
      const id = row.id.trim();
      const name = row.name.trim();
      const executable = row.executable.trim();
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(id) || seen.has(id.toLowerCase())) throw new Error("У каждой версии " + language + " должен быть уникальный идентификатор из латинских букв, цифр, точки, дефиса или подчёркивания.");
      if (!name) throw new Error("Укажите название версии " + language + ".");
      if ((!hasTemplate(executable) && !/^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(executable)) || executable.includes("\u0000")) throw new Error("Укажите абсолютный путь к исполняемому файлу " + language + ".");
      seen.add(id.toLowerCase());
      const output_encoding = row.output_encoding || "utf-8";
      if (!["utf-8", "cp866", "cp1251"].includes(output_encoding)) throw new Error("Выберите поддерживаемую кодировку вывода " + language + ".");
      return { id, name, executable, output_encoding };
    });
    const args = draft.arguments.split(/\r?\n/).filter(line => line.trim());
    if (args.some(arg => arg.includes("\u0000"))) throw new Error("Аргументы " + language + " не должны содержать NUL.");
    return { enabled: draft.enabled === true, settings: { versions, arguments: args, cwd: draft.cwd.trim() || null } };
  }
  function powershellPlugin(draft) { return interpreterPlugin(draft, "PowerShell"); }
  function pythonPlugin(draft) {
    const result = interpreterPlugin(draft, "Python");
    result.settings.env = environment(draft.env || "", draft.env_mode);
    return result;
  }
  function vcenterOrigin(value) {
    if (hasTemplate(value)) return value.trim();
    let url;
    try { url = new URL(value.trim()); } catch { throw new Error("Укажите HTTPS-адрес vCenter, например https://vc.example."); }
    if (url.protocol !== "https:" || url.username || url.password || !url.hostname || (url.pathname && url.pathname !== "/") || url.search || url.hash || url.port === "0") throw new Error("Адрес vCenter должен содержать только HTTPS, имя сервера и при необходимости порт.");
    return url.origin;
  }
  function vspherePlugin(draft) {
    const seen = new Set();
    const vcenters = draft.vcenters.map(row => {
      const id = row.id.trim();
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(id) || seen.has(id.toLowerCase())) throw new Error("У каждого vCenter должен быть уникальный идентификатор из латинских букв, цифр, точки, дефиса или подчёркивания.");
      const name = row.name.trim();
      const username = row.username.trim();
      if (!name || !username) throw new Error("Укажите название vCenter и логин.");
      const url = vcenterOrigin(row.url);
      const password = row.password || "";
      if (typeof password !== "string" || password.includes("\u0000")) throw new Error("Пароль vCenter должен быть строкой без NUL.");
      if (!password && !row.password_set) throw new Error("Укажите пароль для нового vCenter.");
      if (!password && ((row.original_url && url !== vcenterOrigin(row.original_url)) || (row.original_username && username !== row.original_username) || (row.original_id && id !== row.original_id))) throw new Error("При изменении адреса, логина или идентификатора vCenter введите пароль заново.");
      seen.add(id.toLowerCase());
      const center = { id, name, url, username, verify_tls: true, ca_file: (row.ca_file || "").trim() || null };
      if (password) center.password = password;
      return center;
    });
    return { enabled: draft.enabled === true, settings: { vcenters } };
  }
  function vsphereAction(draft) {
    if (!draft.vcenter) throw new Error("Выберите vCenter. Добавить подключение можно в настройках плагина vSphere 8.");
    if (!["power_on", "power_off"].includes(draft.operation)) throw new Error("Выберите включение или выключение питания ВМ.");
    const result = { vcenter: draft.vcenter, operation: draft.operation, vm_name_source: draft.vm_name_source, vm_name: null, vm_name_pointer: null };
    if (draft.vm_name_source === "manual") {
      if (typeof draft.vm_name !== "string" || !draft.vm_name.trim() || draft.vm_name.length > 1024 || /[\u0000-\u001f\u007f]/.test(draft.vm_name)) throw new Error("Укажите непустое имя ВМ без управляющих символов.");
      result.vm_name = draft.vm_name;
    } else if (draft.vm_name_source === "payload") {
      if (typeof draft.vm_name_pointer !== "string" || (!hasTemplate(draft.vm_name_pointer) && (!draft.vm_name_pointer.startsWith("/") || /~(?![01])/.test(draft.vm_name_pointer))) || /[\u0000-\u001f\u007f]/.test(draft.vm_name_pointer)) throw new Error("Укажите JSON Pointer к имени ВМ, например /vm/name.");
      result.vm_name_pointer = draft.vm_name_pointer;
    } else throw new Error("Выберите источник имени ВМ.");
    return result;
  }
  function providerCategory(provider) { return provider.category || (["powershell", "python"].includes(provider.id) ? "interpreter" : "action"); }
  function providers(data, category) { return (data.plugin_catalog || []).filter(provider => providerCategory(provider) === category); }
  function isInterpreter(data, id) { return providerCategory((data.plugin_catalog || []).find(provider => provider.id === id) || { id }) === "interpreter"; }
  function discoveredVersions(existing, found) {
    function pathKey(value) {
      const path = value.trim();
      return /^(?:[A-Za-z]:[\\/]|\\\\)/.test(path)
        ? "windows:" + path.replace(/\\/g, "/").replace(/\/+$/g, "").toLowerCase()
        : "posix:" + path;
    }
    const paths = new Set(existing.map(version => pathKey(version.executable || "")));
    const ids = new Set(existing.map(version => (version.id || "").trim().toLowerCase()));
    const additions = [];
    for (const version of found) {
      if (!version || typeof version.id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(version.id)
        || typeof version.executable !== "string" || !version.executable.trim()) throw new Error("Сервер вернул некорректный список интерпретаторов.");
      const key = pathKey(version.executable);
      if (paths.has(key)) continue;
      let id = version.id;
      let suffix = 2;
      while (ids.has(id.toLowerCase())) id = version.id + "-" + suffix++;
      additions.push({ id, name: version.name || version.id, executable: version.executable, output_encoding: version.output_encoding || "utf-8" });
      paths.add(key); ids.add(id.toLowerCase());
    }
    return additions;
  }
  function action(draft) {
    const result = {
      type: draft.type,
      timeout_seconds: positive(draft.timeout_seconds, "Таймаут"),
      max_output_bytes: positive(draft.max_output_bytes, "Лимит ответа", true),
    };
    if (draft.templates_enabled !== undefined) result.templates_enabled = draft.templates_enabled === true;
    if (draft.type === "command") {
      if (!draft.executable.trim()) throw new Error("Укажите исполняемый файл команды.");
      result.command = [draft.executable, ...draft.args];
      if (draft.cwd) result.cwd = draft.cwd;
      result.env = environment(draft.env, draft.env_mode);
      result.stdin_from_payload = draft.stdin_from_payload;
    } else if (draft.type === "http") {
      result.url = draft.url.trim();
      result.method = draft.method;
      result.headers = pairs(draft.headers);
      if (draft.body_mode === "forward") result.forward_payload = true;
      else if (draft.body_mode === "json") {
        try { result.body = JSON.parse(draft.body); } catch { throw new Error("Тело HTTP-запроса должно содержать корректный JSON."); }
      } else if (draft.body_mode !== "none") throw new Error("Неизвестный режим тела HTTP-запроса.");
    } else if (draft.type === "plugin") {
      result.plugin = draft.plugin;
      result.enabled = draft.enabled !== false;
      if (draft.plugin === "powershell") {
        if (!draft.script_path.trim() || (!hasTemplate(draft.script_path) && !/\.ps1$/i.test(draft.script_path.trim()))) throw new Error("Укажите путь к файлу скрипта .ps1.");
        if (!draft.version) throw new Error("Выберите версию PowerShell. Добавить её можно в разделе «Интерпретаторы».");
        result.settings = { version: draft.version, script_path: draft.script_path.trim(), parameters: parameters(draft.parameters), cwd: draft.cwd.trim() || null, stdin_from_payload: draft.stdin_from_payload === true };
      } else if (draft.plugin === "python") {
        if (!draft.script_path.trim() || (!hasTemplate(draft.script_path) && !/\.py$/i.test(draft.script_path.trim()))) throw new Error("Укажите путь к файлу скрипта .py.");
        if (!draft.version) throw new Error("Выберите версию Python. Добавить её можно в разделе «Интерпретаторы».");
        if (!Array.isArray(draft.arguments) || draft.arguments.some(value => typeof value !== "string" || value.includes("\u0000"))) throw new Error("Аргументы скрипта Python должны быть строками без NUL.");
        result.settings = { version: draft.version, script_path: draft.script_path.trim(), arguments: [...draft.arguments], cwd: draft.cwd.trim() || null, env: environment(draft.env || "", draft.env_mode), stdin_from_payload: draft.stdin_from_payload === true };
      } else if (draft.plugin === "vsphere") {
        result.settings = vsphereAction(draft);
      } else result.settings = structuredClone(draft.settings || {});
    } else throw new Error("Неизвестный тип действия.");
    return result;
  }
  function catalog(data) {
    const value = structuredClone(data);
    value.webhook = value.webhook || {};
    value.security = value.security || {};
    for (const key of ["roles", "users", "tokens"]) value.security[key] = value.security[key] || {};
    value.general = value.general || {};
    value.plugins = value.plugins || {};
    value.plugin_catalog = value.plugin_catalog || [];
    return value;
  }
  function payload(data) { return { revision: data.revision, webhook: data.webhook, security: data.security, plugins: data.plugins || {} }; }
  function pluginEnabled(data, id) { return data.plugins?.[id]?.enabled === true; }
  function actionState(data, item) {
    if (item.type !== "plugin") return { enabled: true, reason: "" };
    if (item.enabled === false) return { enabled: false, reason: "Действие выключено" };
    if (!pluginEnabled(data, item.plugin)) return { enabled: false, reason: isInterpreter(data, item.plugin) ? "Интерпретатор выключен" : "Плагин выключен" };
    return { enabled: true, reason: "" };
  }
  function actionLabel(data, item) {
    if (item.type === "command") return "Команда";
    if (item.type === "http") return "HTTP";
    return (data.plugin_catalog || []).find(plugin => plugin.id === item.plugin)?.action_name || ({ powershell: "Скрипт PowerShell", python: "Скрипт Python", vsphere: "Питание виртуальной машины" }[item.plugin] || item.plugin);
  }
  function filterLogs(entries, level = "ALL", query = "") {
    const search = query.toLocaleLowerCase("ru");
    return entries.filter(entry => (level === "ALL" || entry.level === level)
      && [entry.timestamp, entry.logger, entry.message].some(value => String(value || "").toLocaleLowerCase("ru").includes(search)));
  }
  function assign(data, collection, name, value, existing = false) {
    const entries = collection === "webhook" ? data.webhook : collection === "plugins" ? data.plugins : data.security[collection];
    if (!existing && Object.hasOwn(entries, name)) throw new Error("Запись с таким именем уже существует.");
    if (existing && !Object.hasOwn(entries, name)) throw new Error("Эта запись уже удалена. Закройте форму и обновите список.");
    if (collection === "tokens" && existing) {
      if (value.user !== entries[name].user) throw new Error("Пользователь этого токена изменён. Закройте форму и откройте её заново.");
      if (value.sha256 !== entries[name].sha256) throw new Error("Этот токен уже заменён. Закройте форму и откройте её заново.");
      value = { ...entries[name], ...value, sha256: entries[name].sha256 };
    }
    Object.defineProperty(entries, name, { value, enumerable: true, configurable: true, writable: true });
  }
  function groups(data) { return [...new Set(Object.values(data.webhook).flatMap(hook => hook.groups || []))].sort(); }
  function enabled(item) { return item.enabled !== false; }
  function tokenRoles(item) { return item.roles == null ? "Все роли пользователя" : (item.roles.join(", ") || "Без прав"); }
  function detail(error) {
    if (typeof error === "string") return error;
    if (Array.isArray(error)) return error.map(item => {
      if (typeof item === "string") return item;
      const location = Array.isArray(item.loc) ? item.loc.join(".") : "";
      return location + (location ? ": " : "") + (item.msg || item.type || "некорректное значение");
    }).join("; ");
    return "Запрос не выполнен. Проверьте настройки и повторите попытку.";
  }
  return { namePattern, hasTemplate, names, pairs, formatPairs, environment, parameters, powershellPlugin, pythonPlugin, vspherePlugin, vsphereAction, providerCategory, providers, isInterpreter, discoveredVersions, action, catalog, payload, pluginEnabled, actionState, actionLabel, filterLogs, assign, groups, enabled, tokenRoles, detail };
})();

if (typeof module !== "undefined" && module.exports) module.exports = HookboxForms;

if (typeof document !== "undefined") (() => {
  const $ = selector => document.querySelector(selector);
  const state = { csrf: "", data: null, view: "hooks", tab: "roles", search: "", busy: false };
  const logs = { entries: [], level: "ALL", query: "", auto: false, loading: false, error: "" };
  let logTimer = null;
  let logGeneration = 0;
  let editorSubmit = null;
  let editorCleanup = null;
  let editorGeneration = 0;
  let lastFocus = null;
  const F = HookboxForms;

  function element(tag, attributes = {}, children = []) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
      if (value == null) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (["checked", "disabled", "readOnly", "required", "hidden", "multiple"].includes(key)) node[key] = value;
      else if (key === "value") node.value = value;
      else node.setAttribute(key, value);
    }
    for (const child of (Array.isArray(children) ? children : [children])) {
      if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  function button(text, className, handler, attributes = {}) {
    const node = element("button", { type: "button", class: className, text, ...attributes });
    if (handler) node.addEventListener("click", handler);
    return node;
  }
  function inputField(label, options = {}, help = "") {
    const tag = options.tag || "input";
    const attrs = { ...options }; delete attrs.tag;
    const input = element(tag, { type: "text", ...attrs });
    const labelNode = element("label", { class: "field" }, [element("span", { text: label }), input]);
    if (help) labelNode.append(element("span", { class: "help", text: help }));
    return { input, node: labelNode };
  }
  function templateHelp() {
    return element("div", { class: "notice template-help" }, [
      element("strong", { text: "Подстановка из payload" }),
      element("p", { text: "В текстовых полях: {{ payload.vm.name }}, {{ payload['key-name'] }} или {{ payload.items[0] }}. Включите подстановку у нужного действия; она применяется также к используемым настройкам плагина или интерпретатора." }),
      element("p", { text: "Фильтры: |default('значение'), |tojson, |urlencode. Для буквальных скобок: {{ '{{' }}. Отсутствующее значение или ошибочное выражение заменяется пустой строкой с предупреждением в «Логах». Типы, идентификаторы и выбор из списков остаются постоянными." }),
    ]);
  }
  function selectField(label, choices, value, help = "") {
    const field = inputField(label, { tag: "select" }, help);
    field.input.removeAttribute("type");
    for (const [id, title] of choices) field.input.append(element("option", { value: id, text: title }));
    field.input.value = value;
    return field;
  }
  function checkbox(title, checked, help = "") {
    const input = element("input", { type: "checkbox", checked });
    const text = element("span", { text: title });
    if (help) text.append(element("small", { text: help }));
    return { input, node: element("label", { class: "check-row" }, [input, text]) };
  }
  function choices(title, values, selected = [], labels = {}) {
    const container = element("div", { class: "choice-list" });
    const inputs = values.map(value => {
      const field = checkbox(labels[value] || value, selected.includes(value));
      container.append(field.node);
      return { value, input: field.input };
    });
    if (!values.length) container.append(element("span", { class: "help", text: "Пока нет доступных значений." }));
    return { node: element("div", {}, [element("p", { class: "field-caption", text: title }), container]), value: () => inputs.filter(item => item.input.checked).map(item => item.value) };
  }
  function environmentEditor(values = {}, help = "") {
    const multiline = Object.values(values).some(item => /[\r\n]/.test(item));
    const mode = selectField("Формат переменных окружения", [["pairs", "Пары ИМЯ=значение"], ["json", "JSON-объект (для многострочных значений)"]], multiline ? "json" : "pairs");
    const field = inputField("Переменные окружения", { tag: "textarea", value: multiline ? JSON.stringify(values, null, 2) : F.formatPairs(values), placeholder: "APP_ENV=production" }, help || "По одной паре ИМЯ=значение на строке. Для многострочных значений выберите JSON-объект.");
    let previousMode = mode.input.value;
    mode.input.addEventListener("change", () => {
      try {
        const data = F.environment(field.input.value, previousMode);
        if (mode.input.value === "pairs" && Object.values(data).some(item => /[\r\n]/.test(item))) throw new Error("Для многострочных переменных окружения используйте JSON-объект.");
        field.input.value = mode.input.value === "json" ? JSON.stringify(data, null, 2) : F.formatPairs(data);
        previousMode = mode.input.value;
      } catch (error) { mode.input.value = previousMode; formError(error); }
    });
    return { node: element("div", {}, [mode.node, field.node]), draft: () => ({ env: field.input.value, env_mode: mode.input.value }) };
  }
  function notice(message, error = false) {
    const node = $("#global-notice");
    node.className = "notice" + (error ? " error" : "");
    node.textContent = message;
    node.hidden = !message;
  }
  function formError(error) {
    const node = $("#editor-error");
    node.replaceChildren(document.createTextNode(error.message));
    node.hidden = false;
    if (error.status === 409) node.append(button("Обновить данные", "text-button", async () => {
      try {
        await refresh(false);
        node.textContent = "Данные обновлены. Введённые значения остались в форме. Проверьте их и сохраните ещё раз.";
      } catch (failure) { node.textContent = failure.message; }
    }));
  }
  async function api(path, options = {}) {
    const headers = { Accept: "application/json", ...options.headers };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (state.csrf && options.method && options.method !== "GET") headers["X-CSRF-Token"] = state.csrf;
    let response;
    try {
      response = await fetch("/admin/api" + path, { ...options, headers, credentials: "same-origin", cache: "no-store", body: options.body === undefined ? undefined : JSON.stringify(options.body) });
    } catch { throw new Error("Нет связи с сервером. Проверьте подключение и повторите попытку."); }
    if (response.status === 204) return null;
    let data;
    try { data = await response.json(); } catch { throw new Error("Сервер вернул неожиданный ответ. Обновите страницу или проверьте журнал сервиса."); }
    if (!response.ok) {
      const message = response.status === 409 ? "Конфигурация уже изменена в другой вкладке. Обновите данные перед сохранением; ваша форма останется открытой." : F.detail(data.detail || data.error);
      const error = new Error(message); error.status = response.status;
      if (response.status === 401 && path !== "/login" && path !== "/session") showLogin("Сессия завершилась. Войдите снова.");
      throw error;
    }
    return data;
  }
  async function refresh(showMessage = true) {
    state.data = F.catalog(await api("/config"));
    render();
    if (showMessage) notice("Данные обновлены.");
  }
  async function saveCatalog(mutator) {
    const next = structuredClone(state.data);
    mutator(next);
    state.data = F.catalog(await api("/config", { method: "PUT", body: F.payload(next) }));
    render();
  }
  function showLogin(message = "") {
    stopLogPolling();
    state.csrf = ""; state.data = null;
    $("#boot").hidden = true; $("#app").hidden = true; $("#login").hidden = false;
    cleanupEditor();
    if ($("#editor").open) $("#editor").close();
    $("#login-error").textContent = message; $("#login-error").hidden = !message;
    $("#login-form [name=password]").value = "";
  }
  async function showApp() {
    await refresh(false);
    $("#boot").hidden = true; $("#login").hidden = true; $("#app").hidden = false;
  }
  function cleanupEditor() { const cleanup = editorCleanup; editorCleanup = null; if (cleanup) cleanup(); }
  function modal(title, fill, submit, submitLabel = "Сохранить", danger = false) {
    cleanupEditor();
    editorGeneration += 1;
    lastFocus = document.activeElement;
    $("#editor-title").textContent = title;
    $("#editor-body").replaceChildren();
    $("#editor-error").hidden = true;
    $("#editor-submit").textContent = submitLabel;
    $("#editor-submit").className = "button " + (danger ? "danger" : "primary");
    $("#editor-submit").hidden = !submit;
    $("#editor-cancel").textContent = submit ? "Отмена" : "Закрыть";
    editorSubmit = submit;
    fill($("#editor-body"));
    if (!$("#editor").open) $("#editor").showModal();
  }
  function closeModal() { if (!state.busy) { cleanupEditor(); $("#editor").close(); } }
  $("#editor-close").addEventListener("click", closeModal);
  $("#editor-cancel").addEventListener("click", closeModal);
  $("#editor").addEventListener("cancel", event => { if (state.busy) event.preventDefault(); });
  $("#editor").addEventListener("close", () => { cleanupEditor(); if (lastFocus && lastFocus.isConnected) lastFocus.focus(); });
  $("#editor-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (state.busy || !editorSubmit) return;
    state.busy = true;
    $("#editor-submit").disabled = true; $("#editor-cancel").disabled = true; $("#editor-close").disabled = true;
    $("#editor-error").hidden = true;
    try {
      const after = await editorSubmit();
      cleanupEditor();
      $("#editor").close();
      if (typeof after === "function") after();
    } catch (error) { formError(error); }
    finally {
      state.busy = false;
      $("#editor-submit").disabled = false; $("#editor-cancel").disabled = false; $("#editor-close").disabled = false;
    }
  });
  $("#login-form").addEventListener("submit", async event => {
    event.preventDefault();
    const submit = $("#login-form button"); submit.disabled = true;
    $("#login-error").hidden = true;
    try {
      const session = await api("/login", { method: "POST", body: { username: "admin", password: $("#login-form [name=password]").value } });
      state.csrf = session.csrf;
      await showApp();
      $("#login-form [name=password]").value = "";
    } catch (error) { $("#login-error").textContent = error.message; $("#login-error").hidden = false; }
    finally { submit.disabled = false; }
  });
  async function logout() {
    try { await api("/logout", { method: "POST" }); showLogin(); }
    catch (error) { notice(error.message, true); }
  }
  $("#logout").addEventListener("click", logout);
  $("#logout-mobile").addEventListener("click", logout);
  document.querySelectorAll("[data-view]").forEach(node => node.addEventListener("click", () => {
    state.view = node.dataset.view; state.search = ""; notice(""); render();
  }));

  function pageHeading(title, subtitle, addLabel, addHandler) {
    const buttons = element("div", { class: "heading-actions" }, [button("Обновить", "button secondary", () => refresh().catch(error => notice(error.message, true)))]);
    if (addLabel) buttons.append(button("+  " + addLabel, "button primary", addHandler));
    return element("div", { class: "page-heading" }, [element("div", {}, [element("h1", { text: title }), element("p", { text: subtitle })]), buttons]);
  }
  function summary(cards) {
    return element("div", { class: "summary-grid" }, cards.map(([value, label, icon]) => element("div", { class: "summary-card" }, [element("span", { class: "summary-icon", "aria-hidden": "true", text: icon }), element("div", {}, [element("div", { class: "summary-value", text: value }), element("div", { class: "summary-label", text: label })])])));
  }
  function chips(values, className = "") {
    return element("div", { class: "chips" }, values.length ? values.map(value => element("span", { class: "chip " + className, text: value })) : element("span", { class: "muted", text: "—" }));
  }
  function status(value) { return element("span", { class: "state-chip" + (value ? " enabled" : ""), text: value ? "Включён" : "Выключен" }); }
  function table(headers, rows) {
    const node = element("table");
    node.append(element("thead", {}, element("tr", {}, headers.map(text => element("th", { scope: "col", text })))));
    node.append(element("tbody", {}, rows));
    return element("div", { class: "table-scroll" }, node);
  }
  function empty(title, text, label, handler) {
    const node = element("div", { class: "empty-state" }, [element("div", { class: "empty-icon", "aria-hidden": "true", text: "↗" }), element("h3", { text: title }), element("p", { text })]);
    if (label) node.append(button(label, "button primary", handler));
    return node;
  }
  function render() {
    if (!state.data) return;
    stopLogPolling();
    $("#nav-count").textContent = Object.keys(state.data.webhook).length;
    $("#revision").textContent = "Ревизия " + state.data.revision;
    $("#current-section").textContent = { hooks: "Вебхуки", access: "Доступ", interpreters: "Интерпретаторы", plugins: "Плагины", logs: "Логи", server: "Сервер" }[state.view];
    document.querySelectorAll("[data-view]").forEach(node => {
      node.classList.toggle("active", node.dataset.view === state.view);
      if (node.dataset.view === state.view) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current");
    });
    $("#page").replaceChildren();
    if (state.view === "hooks") renderHooks();
    else if (state.view === "access") renderAccess();
    else if (state.view === "interpreters") renderProviders(true);
    else if (state.view === "plugins") renderProviders(false);
    else if (state.view === "logs") renderLogs();
    else renderServer();
  }
  function renderHooks() {
    const hooks = Object.values(state.data.webhook);
    const page = $("#page");
    page.append(pageHeading("Вебхуки", "Входящие события и действия, которые они запускают.", "Создать вебхук", () => editHook()));
    page.append(summary([[hooks.length, "Всего вебхуков", "↗"], [hooks.filter(F.enabled).length, "Включено", "✓"], [F.groups(state.data).length, "Групп", "◈"]]));
    const search = element("input", { type: "search", placeholder: "Найти по имени, пути или группе…", value: state.search, "aria-label": "Поиск вебхуков" });
    const rows = element("div");
    const panel = element("section", { class: "panel", "aria-label": "Список вебхуков" }, [element("div", { class: "panel-toolbar" }, [element("h2", { text: "Все вебхуки" }), element("div", { class: "search" }, search)]), rows]);
    page.append(panel, element("p", { class: "below-note" }, [element("span", { text: "ⓘ", "aria-hidden": "true" }), "Для вызова вебхука требуется Bearer-токен с доступом к нему или его группе."]));
    function updateRows() {
      const query = state.search.toLocaleLowerCase("ru");
      const entries = Object.entries(state.data.webhook).filter(([name, hook]) => [name, hook.path || "/hooks/" + name, ...(hook.groups || [])].some(value => value.toLocaleLowerCase("ru").includes(query)));
      if (!entries.length) {
        rows.replaceChildren(empty(query ? "Ничего не найдено" : "Создайте первый вебхук", query ? "Попробуйте другое имя или название группы." : "Добавьте команду или HTTP-запрос, который будет запускаться при получении события.", query ? null : "Создать вебхук", () => editHook()));
        return;
      }
      rows.replaceChildren(table(["Вебхук", "Группы", "Действия", "Статус", "Управление"], entries.map(([name, hook]) => element("tr", {}, [
        element("td", {}, [element("div", { class: "hook-name", text: name }), element("div", { class: "hook-path", text: hook.path || "/hooks/" + name }), chips(hook.allowed_methods || ["POST"], "method")]),
        element("td", {}, chips(hook.groups || [])),
        element("td", {}, element("div", { class: "action-summary" }, (hook.actions || []).map(action => {
          const effective = F.actionState(state.data, action);
          return element("div", { class: effective.enabled ? "" : "disabled-action", text: F.actionLabel(state.data, action) + (effective.enabled ? "" : " · " + effective.reason.toLowerCase()) });
        }))),
        element("td", {}, status(F.enabled(hook))),
        element("td", {}, element("div", { class: "row-actions" }, [button("Изменить", "text-button", () => editHook(name), { "aria-label": "Изменить вебхук " + name }), button("Удалить", "text-button danger-text", () => removeEntity("webhook", name), { "aria-label": "Удалить вебхук " + name })])),
      ]))));
    }
    search.addEventListener("input", () => { state.search = search.value; updateRows(); });
    updateRows();
  }
  function actionEditor(initial, index, controls) {
    const card = element("section", { class: "action-card" });
    const count = element("span", { class: "action-number", text: index + 1 });
    const controlsNode = element("div", { class: "action-controls" }, [
      button("↑", "icon-button", () => controls.move(-1), { "aria-label": "Переместить действие вверх" }),
      button("↓", "icon-button", () => controls.move(1), { "aria-label": "Переместить действие вниз" }),
      button("×", "icon-button", controls.remove, { "aria-label": "Удалить действие" }),
    ]);
    card.append(element("header", { class: "action-card-header" }, [element("div", { class: "action-card-title" }, [count, "Действие"]), controlsNode]));
    const body = element("div", { class: "action-card-body" });
    const pluginOptions = (state.data.plugin_catalog || []).map(plugin => ["plugin:" + plugin.id, plugin.action_name || plugin.name]);
    if (initial.type === "plugin" && !pluginOptions.some(([id]) => id === "plugin:" + initial.plugin)) pluginOptions.push(["plugin:" + initial.plugin, F.actionLabel(state.data, initial)]);
    const type = selectField("Тип действия", [["command", "Запустить команду"], ["http", "Выполнить HTTP-запрос"], ...pluginOptions], initial.type === "plugin" ? "plugin:" + initial.plugin : initial.type || "command");
    const specific = element("div");
    const timeout = inputField("Таймаут, секунд", { type: "number", min: "0.001", step: "any", required: true, value: initial.timeout_seconds || 30 });
    const output = inputField("Лимит ответа, байт", { type: "number", min: "1", step: "1", required: true, value: initial.max_output_bytes || 65536 });
    const templates = checkbox("Подстановка из payload", initial.templates_enabled === true, "Для новых действий включена по умолчанию. В существующих включите её явно, чтобы сохранить прежние буквальные значения.");
    body.append(type.node, templates.node, templateHelp(), specific, element("div", { class: "form-grid" }, [timeout.node, output.node]));
    card.append(body);
    let readSpecific;
    function renderSpecific(value = {}) {
      specific.replaceChildren();
      if (type.input.value === "command") {
        const executable = inputField("Исполняемый файл", { required: true, value: (value.command || [""])[0], placeholder: "python, powershell.exe или полный путь" }, "Команда запускается напрямую. Для shell-скрипта укажите интерпретатор явно.");
        const argsNode = element("div", { class: "arguments" });
        const argRows = element("div");
        const args = [];
        function addArgument(argument = "") {
          const input = element("textarea", { rows: "1", value: argument, "aria-label": "Аргумент команды", placeholder: "Аргумент (может быть пустым)" });
          const row = element("div", { class: "argument-row" });
          const item = { row, input };
          row.append(input, button("×", "icon-button", () => { args.splice(args.indexOf(item), 1); row.remove(); }, { "aria-label": "Удалить аргумент" }));
          args.push(item); argRows.append(row);
        }
        (value.command || []).slice(1).forEach(addArgument);
        argsNode.append(element("p", { class: "field-caption", text: "Аргументы" }), argRows, button("+ Добавить аргумент", "text-button", () => addArgument()), element("p", { class: "argument-help", text: "Каждое поле — один аргумент. Пробелы и кавычки передаются буквально." }));
        const cwd = inputField("Рабочая папка", { value: value.cwd || "", placeholder: "По умолчанию — папка конфигурации" });
        const multilineEnv = Object.values(value.env || {}).some(item => /[\r\n]/.test(item));
        const envMode = selectField("Формат переменных окружения", [["pairs", "Пары ИМЯ=значение"], ["json", "JSON-объект (для многострочных значений)"]], multilineEnv ? "json" : "pairs");
        const env = inputField("Переменные окружения", { tag: "textarea", value: multilineEnv ? JSON.stringify(value.env, null, 2) : F.formatPairs(value.env), placeholder: "PYTHONIOENCODING=utf-8" }, "В обычном формате — по одной паре ИМЯ=значение на строке. В JSON значения должны быть строками.");
        let previousEnvMode = envMode.input.value;
        envMode.input.addEventListener("change", () => {
          try {
            const values = F.environment(env.input.value, previousEnvMode);
            if (envMode.input.value === "pairs" && Object.values(values).some(item => /[\r\n]/.test(item))) throw new Error("Для многострочных переменных окружения используйте JSON-объект.");
            env.input.value = envMode.input.value === "json" ? JSON.stringify(values, null, 2) : F.formatPairs(values);
            previousEnvMode = envMode.input.value;
          } catch (error) { envMode.input.value = previousEnvMode; formError(error); }
        });
        const stdin = checkbox("Передавать JSON события в stdin", value.stdin_from_payload !== false);
        specific.append(executable.node, argsNode, cwd.node, envMode.node, env.node, stdin.node);
        readSpecific = () => ({ executable: executable.input.value, args: args.map(item => item.input.value), cwd: cwd.input.value, env: env.input.value, env_mode: envMode.input.value, stdin_from_payload: stdin.input.checked });
      } else if (type.input.value === "http") {
        const url = inputField("URL запроса", { required: true, value: value.url || "", placeholder: "https://service.example/api/action" });
        const method = selectField("HTTP-метод", ["GET", "POST", "PUT", "PATCH", "DELETE"].map(item => [item, item]), value.method || "POST");
        const headers = inputField("Заголовки запроса", { tag: "textarea", value: F.formatPairs(value.headers), placeholder: "Authorization=Bearer …" }, "По одной паре Имя=значение на строке. Входящий токен автоматически не пересылается.");
        const bodyMode = selectField("Тело запроса", [["none", "Без тела"], ["forward", "Передать JSON входящего события"], ["json", "Отправить заданный JSON"]], value.forward_payload ? "forward" : Object.hasOwn(value, "body") ? "json" : "none");
        const requestBody = inputField("JSON", { tag: "textarea", value: Object.hasOwn(value, "body") ? JSON.stringify(value.body, null, 2) : "", placeholder: "{\"message\": \"hello\"}" }, "Значение null отправляется как JSON null, а не как пустое тело.");
        function toggleBody() { requestBody.node.hidden = bodyMode.input.value !== "json"; }
        bodyMode.input.addEventListener("change", toggleBody); toggleBody();
        specific.append(element("div", { class: "form-grid" }, [url.node, method.node]), headers.node, bodyMode.node, requestBody.node);
        readSpecific = () => ({ url: url.input.value, method: method.input.value, headers: headers.input.value, body_mode: bodyMode.input.value, body: requestBody.input.value });
      } else {
        const pluginId = type.input.value.slice("plugin:".length);
        const interpreter = F.isInterpreter(state.data, pluginId);
        const active = checkbox("Действие включено", value.enabled !== false);
        const warning = element("p", { class: "notice info", text: interpreter ? "Интерпретатор выключен. Действие сохранится в конфигурации и будет пропускаться при выполнении вебхука. Включить его можно в разделе «Интерпретаторы»." : "Плагин выключен. Это действие сохранится в конфигурации и будет пропускаться при выполнении вебхука. Включить плагин можно в разделе «Плагины»." });
        warning.hidden = F.pluginEnabled(state.data, pluginId);
        function updateState() { card.classList.toggle("action-is-disabled", !active.input.checked || !F.pluginEnabled(state.data, pluginId)); }
        active.input.addEventListener("change", updateState); updateState();
        specific.append(warning, active.node);
        const settings = value.settings || {};
        if (pluginId === "powershell") {
          const versions = state.data.plugins.powershell?.settings?.versions || [];
          const versionOptions = versions.map(version => [version.id, version.name || version.id]);
          if (settings.version && !versions.some(version => version.id === settings.version)) versionOptions.push([settings.version, settings.version + " (версия не настроена)"]);
          if (!versionOptions.length) versionOptions.push(["", "Сначала добавьте версию в разделе «Интерпретаторы»"]);
          const version = selectField("Версия PowerShell", versionOptions, settings.version || versionOptions[0][0]);
          const script = inputField("Файл скрипта .ps1", { required: true, value: settings.script_path || "", placeholder: "scripts/deploy.ps1" }, "Абсолютный путь или путь относительно папки конфигурации.");
          const parameters = [];
          const rows = element("div");
          function addParameter(value = {}) {
            const name = inputField("Имя параметра", { value: value.name || "", placeholder: "Environment", required: true });
            const parameterValue = inputField("Значение", { tag: "textarea", rows: "1", value: value.value || "", placeholder: "production" });
            const row = element("div", { class: "parameter-row" });
            const item = { name, value: parameterValue };
            row.append(name.node, parameterValue.node, button("×", "icon-button", () => { parameters.splice(parameters.indexOf(item), 1); row.remove(); }, { "aria-label": "Удалить параметр PowerShell" }));
            parameters.push(item); rows.append(row);
          }
          (settings.parameters || []).forEach(addParameter);
          const parameterEditor = element("section", { class: "arguments" }, [element("p", { class: "field-caption", text: "Параметры скрипта" }), rows, button("+ Добавить параметр", "text-button", () => addParameter()), element("p", { class: "argument-help", text: "Имя указывается без дефиса. Каждое значение передаётся буквально; пробелы и кавычки экранировать не нужно. Значения — строки, включая пустую." })]);
          const cwd = inputField("Рабочая папка", { value: settings.cwd || "", placeholder: state.data.plugins.powershell?.settings?.cwd || "Папка по умолчанию из настроек интерпретатора" }, "Если не задана ни здесь, ни у интерпретатора — используется папка конфигурации.");
          const stdin = checkbox("Передавать JSON события в stdin", settings.stdin_from_payload === true, "Скрипт может прочитать JSON через [Console]::In.ReadToEnd().");
          specific.append(version.node, script.node, parameterEditor, cwd.node, stdin.node);
          readSpecific = () => ({ plugin: pluginId, enabled: active.input.checked, version: version.input.value, script_path: script.input.value, parameters: parameters.map(item => ({ name: item.name.input.value, value: item.value.input.value })), cwd: cwd.input.value, stdin_from_payload: stdin.input.checked });
        } else if (pluginId === "python") {
          const versions = state.data.plugins.python?.settings?.versions || [];
          const versionOptions = versions.map(version => [version.id, version.name || version.id]);
          if (settings.version && !versions.some(version => version.id === settings.version)) versionOptions.push([settings.version, settings.version + " (версия не настроена)"]);
          if (!versionOptions.length) versionOptions.push(["", "Сначала добавьте версию в разделе «Интерпретаторы»"]);
          const version = selectField("Версия Python / окружение", versionOptions, settings.version || versionOptions[0][0], "Для venv выберите Python из нужного окружения.");
          const script = inputField("Файл скрипта .py", { required: true, value: settings.script_path || "", placeholder: "scripts/task.py" }, "Абсолютный путь или путь относительно папки конфигурации.");
          const argumentsList = [];
          const argumentRows = element("div");
          function addArgument(value = "") {
            const input = element("textarea", { rows: "1", value, "aria-label": "Аргумент скрипта Python", placeholder: "Аргумент (может быть пустым)" });
            const row = element("div", { class: "argument-row" });
            const item = { input, row };
            row.append(input, button("×", "icon-button", () => { argumentsList.splice(argumentsList.indexOf(item), 1); row.remove(); }, { "aria-label": "Удалить аргумент Python" }));
            argumentsList.push(item); argumentRows.append(row);
          }
          (settings.arguments || []).forEach(addArgument);
          const argumentsEditor = element("section", { class: "arguments" }, [element("p", { class: "field-caption", text: "Аргументы скрипта" }), argumentRows, button("+ Добавить аргумент", "text-button", () => addArgument()), element("p", { class: "argument-help", text: "Каждое поле — отдельный элемент sys.argv. Пробелы, кавычки и пустые строки передаются буквально. Например, --target и production указываются двумя аргументами." })]);
          const cwd = inputField("Рабочая папка", { value: settings.cwd || "", placeholder: state.data.plugins.python?.settings?.cwd || "Папка по умолчанию из настроек интерпретатора" }, "Если не задана ни здесь, ни у интерпретатора — используется папка конфигурации.");
          const env = environmentEditor(settings.env, "Дополняют окружение из настроек Python. Значения действия имеют приоритет.");
          const stdin = checkbox("Передавать JSON события в stdin", settings.stdin_from_payload === true, "Скрипт может прочитать JSON через json.load(sys.stdin).");
          specific.append(version.node, script.node, argumentsEditor, cwd.node, env.node, stdin.node);
          readSpecific = () => ({ plugin: pluginId, enabled: active.input.checked, version: version.input.value, script_path: script.input.value, arguments: argumentsList.map(item => item.input.value), cwd: cwd.input.value, ...env.draft(), stdin_from_payload: stdin.input.checked });
        } else if (pluginId === "vsphere") {
          const centers = state.data.plugins.vsphere?.settings?.vcenters || [];
          const centerOptions = centers.map(center => [center.id, center.name || center.id]);
          if (settings.vcenter && !centers.some(center => center.id === settings.vcenter)) centerOptions.push([settings.vcenter, settings.vcenter + " (подключение не настроено)"]);
          if (!centerOptions.length) centerOptions.push(["", "Сначала добавьте vCenter в настройках плагина"]);
          const center = selectField("vCenter", centerOptions, settings.vcenter || centerOptions[0][0]);
          const operation = selectField("Действие с ВМ", [["power_on", "Power on — включить питание"], ["power_off", "Power off — выключить питание"]], settings.operation || "power_on", "Power off выключает питание ВМ без завершения гостевой ОС.");
          const source = selectField("Источник имени ВМ", [["manual", "Указать вручную"], ["payload", "Получить из payload хука"]], settings.vm_name_source || "manual");
          const name = inputField("Имя виртуальной машины", { value: settings.vm_name || "", placeholder: "app-server-01", maxlength: "1024" }, "Точное имя ВМ в выбранном vCenter. При нескольких ВМ с одинаковым именем действие завершится ошибкой.");
          const pointer = inputField("Поле payload с именем ВМ", { value: settings.vm_name_pointer || "/vm/name", placeholder: "/vm/name" }, 'JSON Pointer: /vm/name для {"vm":{"name":"app-server-01"}}; /name для верхнего поля. В имени ключа / заменяется на ~1, а ~ на ~0.');
          function toggleSource() {
            const manual = source.input.value === "manual";
            name.node.hidden = !manual; name.input.required = manual;
            pointer.node.hidden = manual; pointer.input.required = !manual;
          }
          source.input.addEventListener("change", toggleSource); toggleSource();
          specific.append(center.node, operation.node, source.node, name.node, pointer.node);
          readSpecific = () => ({ plugin: pluginId, enabled: active.input.checked, vcenter: center.input.value, operation: operation.input.value, vm_name_source: source.input.value, vm_name: name.input.value, vm_name_pointer: pointer.input.value });
        } else {
          const settingsField = inputField("Настройки действия (JSON)", { tag: "textarea", value: JSON.stringify(settings, null, 2) }, "Настройки сохраняются и при выключенном плагине.");
          specific.append(settingsField.node);
          readSpecific = () => {
            let settings;
            try { settings = JSON.parse(settingsField.input.value); } catch { throw new Error("Укажите корректный JSON настроек действия."); }
            if (!settings || Array.isArray(settings) || typeof settings !== "object") throw new Error("Настройки действия должны быть JSON-объектом.");
            return { plugin: pluginId, enabled: active.input.checked, settings };
          };
        }
      }
    }
    renderSpecific(initial);
    type.input.addEventListener("change", () => { card.classList.remove("action-is-disabled"); renderSpecific(); });
    return { card, number: count, read: () => F.action({ type: type.input.value.startsWith("plugin:") ? "plugin" : type.input.value, templates_enabled: templates.input.checked, timeout_seconds: timeout.input.value, max_output_bytes: output.input.value, ...readSpecific() }) };
  }
  function editHook(existing) {
    const hook = existing ? structuredClone(state.data.webhook[existing]) : { actions: [{ type: "command", templates_enabled: true }] };
    let read;
    modal(existing ? "Настройки вебхука" : "Новый вебхук", body => {
      const name = inputField("Имя вебхука", { value: existing || "", required: true, readOnly: !!existing, pattern: F.namePattern, placeholder: "deploy-staging" }, "Латинские буквы, цифры, точка, дефис и подчёркивание.");
      const path = inputField("Путь", { value: hook.path || "", placeholder: "/hooks/имя-вебхука", pattern: "/.*" }, "Если не задан, используется /hooks/имя-вебхука.");
      const methods = choices("Разрешённые HTTP-методы", ["POST", "PUT", "PATCH"], hook.allowed_methods || ["POST"]);
      const groups = inputField("Группы", { value: (hook.groups || []).join(", "), placeholder: "maintenance, staging" }, "Через запятую. Роли группы получают доступ ко всем входящим в неё хукам.");
      const active = checkbox("Вебхук включён", F.enabled(hook));
      const expose = checkbox("Возвращать результат действий", hook.expose_output === true, "Вывод команд и ответы сервисов будут доступны владельцам токена.");
      const actions = [];
      const actionList = element("div");
      function renumber() {
        actions.forEach((item, index) => { item.number.textContent = index + 1; actionList.append(item.card); });
      }
      function addAction(action = { type: "command", templates_enabled: true }) {
        let editor;
        editor = actionEditor(action, actions.length, {
          move: direction => {
            const index = actions.indexOf(editor); const target = index + direction;
            if (target < 0 || target >= actions.length) return;
            [actions[index], actions[target]] = [actions[target], actions[index]]; renumber();
          },
          remove: () => { actions.splice(actions.indexOf(editor), 1); editor.card.remove(); renumber(); },
        });
        actions.push(editor); actionList.append(editor.card);
      }
      (hook.actions || []).forEach(addAction);
      body.append(element("div", { class: "form-grid" }, [name.node, path.node]), methods.node, groups.node, element("div", { class: "form-grid" }, [active.node, expose.node]), element("section", { class: "form-section" }, [element("div", { class: "section-heading" }, [element("h3", { text: "Действия" }), button("+ Добавить действие", "text-button", () => addAction())]), element("p", { class: "help", text: "Выполняются по порядку. При ошибке выполнение цепочки останавливается." }), actionList]));
      read = () => {
        if (!methods.value().length) throw new Error("Выберите хотя бы один разрешённый HTTP-метод.");
        if (!actions.length) throw new Error("Добавьте хотя бы одно действие.");
        const value = { allowed_methods: methods.value(), groups: F.names(groups.input.value), enabled: active.input.checked, expose_output: expose.input.checked, actions: actions.map(item => item.read()) };
        if (path.input.value.trim()) value.path = path.input.value.trim();
        return { name: name.input.value, value };
      };
    }, async () => {
      const item = read();
      await saveCatalog(data => F.assign(data, "webhook", item.name, item.value, !!existing));
      notice("Вебхук «" + item.name + "» сохранён. Изменения уже применены.");
    });
  }
  function removeEntity(kind, name) {
    const title = { webhook: "вебхук", roles: "роль", users: "пользователя", tokens: "токен" }[kind];
    modal("Удалить " + title + "?", body => {
      body.append(element("p", { class: "delete-summary", text: "Вы собираетесь удалить «" + name + "». " + (kind === "tokens" ? "Этот токен сразу перестанет работать." : "Если другие настройки ссылаются на эту запись, сначала измените их.") }));
    }, async () => {
      await saveCatalog(data => { delete (kind === "webhook" ? data.webhook : data.security[kind])[name]; });
      notice("Запись «" + name + "» удалена.");
    }, "Удалить", true);
  }
  function renderAccess() {
    const sec = state.data.security;
    const labels = { roles: "Роли", users: "Пользователи", tokens: "Токены" };
    const addLabel = { roles: "Создать роль", users: "Создать пользователя", tokens: "Выпустить токен" };
    const handler = { roles: () => editRole(), users: () => editUser(), tokens: () => editToken() };
    const page = $("#page");
    page.append(pageHeading("Управление доступом", "Роли определяют права. Пользователи и токены получают нужные роли.", addLabel[state.tab], handler[state.tab]));
    page.append(summary([[Object.keys(sec.roles).length, "Ролей", "◈"], [Object.keys(sec.users).length, "Пользователей", "◎"], [Object.values(sec.tokens).filter(F.enabled).length, "Активных токенов", "⌁"]]));
    const tabs = element("div", { class: "tabs", role: "tablist", "aria-label": "Настройки доступа" });
    for (const [id, label] of Object.entries(labels)) tabs.append(button(label, "tab" + (state.tab === id ? " active" : ""), () => { state.tab = id; notice(""); render(); }, { role: "tab", "aria-selected": String(state.tab === id) }));
    page.append(tabs);
    const entries = Object.entries(sec[state.tab]);
    const panel = element("section", { class: "panel", "aria-label": labels[state.tab] });
    if (!entries.length) panel.append(empty("Здесь пока нет записей", { roles: "Создайте роль с доступом к отдельным хукам или целым группам.", users: "Создайте пользователя и назначьте ему роли перед выпуском токена.", tokens: "Выпустите токен для сервиса, который будет вызывать ваши вебхуки." }[state.tab], addLabel[state.tab], handler[state.tab]));
    else {
      const header = { roles: ["Роль", "Вебхуки", "Группы", "Управление"], users: ["Пользователь", "Роли", "Статус", "Управление"], tokens: ["Токен", "Пользователь / роли", "Статус", "Управление"] }[state.tab];
      panel.append(table(header, entries.map(([name, value]) => {
        const row = element("tr", {}, element("td", {}, element("div", { class: "hook-name", text: name })));
        if (state.tab === "roles") row.append(element("td", {}, chips(value.webhooks || [])), element("td", {}, chips(value.groups || [])));
        if (state.tab === "users") row.append(element("td", {}, chips(value.roles || [])), element("td", {}, status(F.enabled(value))));
        if (state.tab === "tokens") row.append(element("td", {}, [element("div", { text: value.user }), element("div", { class: "muted small", text: F.tokenRoles(value) })]), element("td", {}, status(F.enabled(value))));
        row.append(element("td", {}, element("div", { class: "row-actions" }, [button("Изменить", "text-button", () => ({ roles: editRole, users: editUser, tokens: editToken })[state.tab](name), { "aria-label": "Изменить " + name }), button(state.tab === "tokens" ? "Отозвать" : "Удалить", "text-button danger-text", () => removeEntity(state.tab, name), { "aria-label": "Удалить " + name })])));
        return row;
      })));
    }
    page.append(panel, element("p", { class: "below-note" }, [element("span", { text: "ⓘ", "aria-hidden": "true" }), "Токен может наследовать роли пользователя или использовать только часть из них. Права разных ролей складываются."]));
  }
  function entityName(existing, placeholder) { return inputField("Имя", { value: existing || "", required: true, readOnly: !!existing, pattern: F.namePattern, placeholder }, "Латинские буквы, цифры, точка, дефис и подчёркивание."); }
  async function saveEntity(kind, name, value, existing) {
    await saveCatalog(data => F.assign(data, kind, name, value, !!existing));
    notice("Настройки «" + name + "» сохранены.");
  }
  function editRole(existing) {
    const role = existing ? state.data.security.roles[existing] : {};
    let read;
    modal(existing ? "Настройки роли" : "Новая роль", body => {
      const name = entityName(existing, "operators");
      const hooks = choices("Доступ к вебхукам", ["*", ...Object.keys(state.data.webhook)], role.webhooks || [], { "*": "Все вебхуки (*)" });
      const groups = choices("Доступ к группам", F.groups(state.data), role.groups || []);
      body.append(name.node, hooks.node, groups.node, element("p", { class: "help", text: "Группы задаются в настройках самих хуков. Пустая роль не даёт доступа ни к одному хуку." }));
      read = () => ({ name: name.input.value, value: { webhooks: hooks.value(), groups: groups.value() } });
    }, async () => { const item = read(); await saveEntity("roles", item.name, item.value, existing); });
  }
  function editUser(existing) {
    const user = existing ? state.data.security.users[existing] : {};
    let read;
    modal(existing ? "Настройки пользователя" : "Новый пользователь", body => {
      const name = entityName(existing, "build-server");
      const roles = choices("Роли пользователя", Object.keys(state.data.security.roles), user.roles || []);
      const active = checkbox("Пользователь включён", F.enabled(user), "Отключение пользователя блокирует все его токены.");
      body.append(name.node, roles.node, active.node);
      read = () => ({ name: name.input.value, value: { roles: roles.value(), enabled: active.input.checked } });
    }, async () => { const item = read(); await saveEntity("users", item.name, item.value, existing); });
  }
  function editToken(existing) {
    const token = existing ? state.data.security.tokens[existing] : {};
    if (!Object.keys(state.data.security.users).length) {
      notice("Сначала создайте пользователя: токен должен быть привязан к нему.", true);
      state.tab = "users"; render(); return;
    }
    let read;
    modal(existing ? "Настройки токена" : "Новый токен", body => {
      const name = entityName(existing, "ci-production");
      const user = selectField("Пользователь", Object.keys(state.data.security.users).map(value => [value, value]), token.user || Object.keys(state.data.security.users)[0]);
      if (existing) user.input.disabled = true;
      const inherit = checkbox("Наследовать все роли пользователя", token.roles == null, "Включая роли, которые будут назначены пользователю в будущем.");
      const roleContainer = element("div");
      let roles;
      let selectedRoles = token.roles || [];
      function updateRoles() {
        const allowed = (state.data.security.users[user.input.value] || {}).roles || [];
        roles = choices("Роли этого токена", allowed, selectedRoles.filter(value => allowed.includes(value)));
        roleContainer.replaceChildren(roles.node); roleContainer.hidden = inherit.input.checked;
      }
      user.input.addEventListener("change", () => { selectedRoles = []; updateRoles(); });
      inherit.input.addEventListener("change", () => { roleContainer.hidden = inherit.input.checked; });
      updateRoles();
      const active = checkbox("Токен включён", F.enabled(token));
      body.append(name.node, user.node, inherit.node, roleContainer, active.node, element("p", { class: "help", text: existing ? "Секрет существующего токена повторно не показывается. Чтобы получить новый, выпустите отдельный токен." : "Секрет будет показан один раз после создания. Скопируйте его в настройки вызывающего сервиса." }));
      read = () => ({ name: name.input.value, user: user.input.value, roles: inherit.input.checked ? null : roles.value(), enabled: active.input.checked });
    }, async () => {
      const item = read();
      if (existing) {
        const { name, ...value } = item;
        await saveEntity("tokens", name, { ...token, ...value }, true);
      } else {
        const result = await api("/tokens", { method: "POST", body: { revision: state.data.revision, ...item } });
        const secret = result.token;
        delete result.token;
        state.data = F.catalog(result); render();
        notice("Токен «" + item.name + "» создан.");
        return () => showSecret(item.name, secret);
      }
    }, existing ? "Сохранить" : "Выпустить токен");
  }
  function showSecret(name, secret) {
    modal("Токен создан", body => {
      body.append(element("p", { class: "delete-summary", text: "Сохраните секрет токена «" + name + "». После закрытия этого окна посмотреть его снова будет нельзя." }));
      const value = element("code", { class: "secret-value", text: secret });
      const copy = button("Скопировать токен", "button secondary", async () => {
        try { await navigator.clipboard.writeText(secret); copy.textContent = "Скопировано"; }
        catch { copy.textContent = "Выделите и скопируйте токен вручную"; }
      });
      body.append(value, copy, element("p", { class: "help", text: "Передавайте его в заголовке Authorization: Bearer <токен>." }));
    }, null);
  }
  function renderProviders(interpreters) {
    const page = $("#page");
    const installed = F.providers(state.data, interpreters ? "interpreter" : "action");
    const allActions = Object.values(state.data.webhook).flatMap(hook => hook.actions || []);
    const ids = new Set(installed.map(provider => provider.id));
    const noun = interpreters ? "Интерпретатор" : "Плагин";
    page.append(pageHeading(interpreters ? "Интерпретаторы" : "Плагины", interpreters ? "PowerShell, Python и окружения для запуска ваших скриптов." : "Дополнительные действия для ваших вебхуков. Настройки применяются сразу."));
    page.append(summary([[installed.length, interpreters ? "Типов интерпретаторов" : "Установлено", "⊞"], [installed.filter(plugin => F.pluginEnabled(state.data, plugin.id)).length, "Включено", "✓"], [allActions.filter(action => action.type === "plugin" && ids.has(action.plugin)).length, interpreters ? "Действий со скриптами" : "Действий плагинов", "↗"]]));
    const list = element("div", { class: "plugin-grid" });
    if (!installed.length) list.append(empty(interpreters ? "Интерпретаторы пока не добавлены" : "Плагины пока не установлены", interpreters ? "Доступные типы интерпретаторов появятся здесь." : "Дополнительные плагины действий появятся здесь. PowerShell и Python настраиваются в разделе «Интерпретаторы»."));
    for (const plugin of installed) {
      const config = state.data.plugins[plugin.id];
      const active = F.pluginEnabled(state.data, plugin.id);
      const actions = allActions.filter(action => action.type === "plugin" && action.plugin === plugin.id);
      const description = plugin.description || "Добавляет действие «" + (plugin.action_name || plugin.name) + "».";
      const card = element("section", { class: "panel plugin-card", "aria-label": plugin.name }, [
        element("div", { class: "plugin-card-heading" }, [element("div", {}, [element("span", { class: "eyebrow", text: interpreters ? "ИНТЕРПРЕТАТОР" : "ПЛАГИН ДЕЙСТВИЙ" }), element("h2", { text: plugin.name })]), status(active)]),
        element("p", { class: "plugin-description", text: description }),
        element("div", { class: "plugin-details", text: "В конфигурации: " + actions.length + " действий" + (interpreters ? " · Версий и окружений: " + (config?.settings?.versions || []).length : "") }),
        element("div", { class: "row-actions" }, [button("Настроить", "button secondary", () => editPlugin(plugin)), button(active ? "Выключить" : "Включить", "text-button", async () => {
          if (!active && ((interpreters && !(config?.settings?.versions || []).length) || (plugin.id === "vsphere" && !(config?.settings?.vcenters || []).length))) { editPlugin(plugin, true); return; }
          try {
            await saveCatalog(data => {
              const next = structuredClone(data.plugins[plugin.id] || { settings: {} });
              next.enabled = !active;
              F.assign(data, "plugins", plugin.id, next, Object.hasOwn(data.plugins, plugin.id));
            });
            notice(noun + " «" + plugin.name + "» " + (active ? "выключен. Его действия будут пропускаться." : "включён."));
          } catch (error) { notice(error.message, true); }
        })]),
      ]);
      if (!active && actions.length) card.append(element("p", { class: "plugin-disabled-note", text: "Связанные действия отключены и сохраняются в вебхуках. Остальные действия продолжают выполняться." }));
      list.append(card);
    }
    page.append(list, element("p", { class: "below-note" }, [element("span", { text: "ⓘ", "aria-hidden": "true" }), "Выключение " + (interpreters ? "интерпретатора" : "плагина") + " сохраняет настройки и действия. При выполнении вебхука такие действия пропускаются без ошибки."]));
  }
  function editPlugin(plugin, enable = false) {
    const current = structuredClone(state.data.plugins[plugin.id] || { enabled: false, settings: {} });
    const interpreter = F.isInterpreter(state.data, plugin.id);
    let read;
    modal("Настройки " + (interpreter ? "интерпретатора" : "плагина") + " «" + plugin.name + "»", body => {
      const active = checkbox(interpreter ? "Интерпретатор включён" : "Плагин включён", enable || current.enabled === true, "При выключении связанные действия сохраняются и пропускаются без ошибки.");
      body.append(active.node, templateHelp());
      if (plugin.id === "powershell" || plugin.id === "python") {
        const python = plugin.id === "python";
        const language = python ? "Python" : "PowerShell";
        const settings = current.settings || {};
        const versions = [];
        const rows = element("div");
        const generation = editorGeneration;
        function addVersion(value = {}) {
          const id = inputField("Идентификатор", { value: value.id || "", required: true, pattern: F.namePattern, placeholder: python ? "python314" : "ps7" }, "Стабильное имя для ссылки из действий.");
          const name = inputField("Название в списке", { value: value.name || "", required: true, placeholder: python ? "Python 3.14 / venv проекта" : "PowerShell 7" });
          const executable = inputField("Путь к исполняемому файлу", { value: value.executable || "", required: true, placeholder: python ? "C:\\Project\\.venv\\Scripts\\python.exe" : "C:\\Program Files\\PowerShell\\7\\pwsh.exe" }, python ? "Абсолютный путь к python.exe или python3 на сервере. Для venv укажите его .venv/Scripts/python.exe или .venv/bin/python; активация не требуется." : "Абсолютный путь к powershell.exe или pwsh на сервере Hookbox.");
          const encoding = selectField("Кодировка вывода", [["utf-8", "UTF-8"], ["cp866", "CP866 (DOS)"], ["cp1251", "Windows-1251"]], value.output_encoding || "utf-8", "Выберите кодировку, в которой эта версия " + language + " возвращает stdout и stderr.");
          const card = element("section", { class: "version-card" });
          const item = { id, name, executable, encoding };
          card.append(element("div", { class: "section-heading" }, [element("h3", { text: python ? "Версия Python / окружение" : "Версия PowerShell" }), button("Удалить версию", "text-button danger-text", () => { versions.splice(versions.indexOf(item), 1); card.remove(); })]), element("div", { class: "form-grid" }, [id.node, name.node]), executable.node, encoding.node);
          versions.push(item); rows.append(card);
        }
        (settings.versions || []).forEach(addVersion);
        const readVersions = () => versions.map(item => ({ id: item.id.input.value, name: item.name.input.value, executable: item.executable.input.value, output_encoding: item.encoding.input.value }));
        const discoveryStatus = element("p", { class: "help", role: "status", "aria-live": "polite" });
        let finding = false;
        async function findVersions() {
          if (finding || state.busy) return;
          finding = true; discover.disabled = true;
          discoveryStatus.textContent = "Проверяем стандартные папки и PATH…";
          const isCurrent = () => generation === editorGeneration && $("#editor").open && !state.busy;
          try {
            const result = await api("/interpreters/" + plugin.id + "/discover");
            if (!isCurrent()) return;
            if (!Array.isArray(result.versions)) throw new Error("Сервер вернул некорректный список интерпретаторов.");
            const additions = F.discoveredVersions(readVersions(), result.versions);
            additions.forEach(addVersion);
            discoveryStatus.textContent = !result.versions.length
              ? language + " не найден. Можно добавить версию вручную."
              : additions.length ? "Добавлено версий: " + additions.length + ". Проверьте список и сохраните настройки."
                : "Все найденные версии уже есть в списке.";
          } catch (error) {
            if (isCurrent()) discoveryStatus.textContent = "Не удалось найти версии: " + error.message + " Можно повторить поиск или добавить версию вручную.";
          } finally { finding = false; discover.disabled = false; }
        }
        const discover = button("Найти установленные версии", "button secondary", findVersions);
        const discovery = plugin.can_discover ? element("div", { class: "arguments" }, [discover, discoveryStatus, element("p", { class: "help", text: "Проверяем только стандартные пути установки и PATH сервера. Найденные версии добавляются в эту форму; существующие настройки сохраняются." })]) : null;
        const args = inputField("Общие аргументы " + language, { tag: "textarea", value: (settings.arguments || (python ? ["-u"] : ["-NoProfile", "-NonInteractive"])).join("\n"), placeholder: python ? "-u\n-B" : "-NoProfile\n-NonInteractive" }, python ? "Каждая строка — отдельный аргумент интерпретатора перед файлом скрипта. Например, -u включает вывод без буферизации, -B отключает запись .pyc. Запуск кода через -c и модулей через -m здесь запрещён." : "Каждая строка — отдельный аргумент. Значение опции укажите на следующей строке. Эти аргументы добавляются перед -File. -Command и -File здесь запрещены.");
        const cwd = inputField("Рабочая папка по умолчанию", { value: settings.cwd || "", placeholder: "Папка конфигурации" }, "Действие может переопределить папку. Относительный путь считается от папки конфигурации.");
        body.append(element("section", { class: "form-section" }, [element("div", { class: "section-heading" }, [element("h3", { text: "Доступные версии" }), button("+ Добавить версию", "text-button", () => addVersion())]), element("p", { class: "help", text: "Можно указать несколько установленных версий. Перед удалением или переименованием идентификатора измените ссылающиеся на него действия." }), discovery, rows]), args.node, cwd.node);
        const env = python ? environmentEditor(settings.env, "Применяются к каждому скрипту Python. Настройки действия могут переопределить эти значения.") : null;
        if (env) body.append(env.node);
        read = () => (python ? F.pythonPlugin : F.powershellPlugin)({ enabled: active.input.checked, versions: readVersions(), arguments: args.input.value, cwd: cwd.input.value, ...(env ? env.draft() : {}) });
        if (plugin.can_discover) void findVersions();
      } else if (plugin.id === "vsphere") {
        const centers = [];
        editorCleanup = () => centers.forEach(item => { item.password.input.value = ""; });
        const rows = element("div");
        function addCenter(value = {}) {
          const id = inputField("Идентификатор vCenter", { value: value.id || "", required: true, readOnly: !!value.id, pattern: F.namePattern, placeholder: "production" }, "Стабильное имя для выбора в действиях.");
          const name = inputField("Название vCenter", { value: value.name || "", required: true, placeholder: "Основной vCenter" });
          const url = inputField("Адрес vCenter", { value: value.url || "", required: true, placeholder: "https://vc.example" }, "HTTPS-адрес vCenter Server 8. Версии ниже и выше 8 не поддерживаются.");
          const username = inputField("Логин vCenter", { value: value.username || "", required: true, autocomplete: "off", placeholder: "automation@vsphere.local" });
          const password = inputField("Пароль vCenter", { type: "password", value: "", required: value.password_set !== true, autocomplete: "new-password", placeholder: value.password_set ? "Сохранён. Оставьте пустым, чтобы не менять" : "Введите пароль" }, value.password_set ? "Пароль сохранён и повторно не показывается. При изменении адреса или логина введите пароль заново." : "Пароль будет сохранён на сервере и не будет возвращаться в панель.");
          const ca = inputField("Файл доверенного CA", { value: value.ca_file || "", placeholder: "Необязательно: certs/vcenter-ca.pem" }, "Проверка TLS включена всегда. Для собственного центра сертификации укажите PEM-файл на сервере Hookbox; относительный путь считается от config.yaml.");
          const card = element("section", { class: "version-card vcenter-card" });
          const item = { id, name, url, username, password, ca, original: { id: value.id, url: value.url, username: value.username, password_set: value.password_set === true } };
          card.append(element("div", { class: "section-heading" }, [element("h3", { text: "Подключение vCenter" }), button("Удалить vCenter", "text-button danger-text", () => { password.input.value = ""; centers.splice(centers.indexOf(item), 1); card.remove(); })]), element("div", { class: "form-grid" }, [id.node, name.node]), url.node, element("div", { class: "form-grid" }, [username.node, password.node]), ca.node);
          centers.push(item); rows.append(card);
        }
        (current.settings?.vcenters || []).forEach(addCenter);
        body.append(element("section", { class: "form-section" }, [element("div", { class: "section-heading" }, [element("h3", { text: "Подключения к vCenter" }), button("+ Добавить vCenter", "text-button", () => addCenter())]), element("p", { class: "help", text: "Укажите отдельное подключение для каждого vCenter. В действии выбираются подключение, операция и источник имени ВМ. Поддерживается только vSphere 8." }), rows]));
        read = () => F.vspherePlugin({ enabled: active.input.checked, vcenters: centers.map(item => ({ id: item.id.input.value, name: item.name.input.value, url: item.url.input.value, username: item.username.input.value, password: item.password.input.value, ca_file: item.ca.input.value, password_set: item.original.password_set, original_id: item.original.id, original_url: item.original.url, original_username: item.original.username })) });
      } else {
        const settings = inputField("Настройки плагина (JSON)", { tag: "textarea", value: JSON.stringify(current.settings || {}, null, 2) });
        body.append(settings.node);
        read = () => {
          let value;
          try { value = JSON.parse(settings.input.value); } catch { throw new Error("Укажите корректный JSON настроек плагина."); }
          if (!value || Array.isArray(value) || typeof value !== "object") throw new Error("Настройки плагина должны быть JSON-объектом.");
          return { enabled: active.input.checked, settings: value };
        };
      }
    }, async () => {
      const value = read();
      await saveCatalog(data => F.assign(data, "plugins", plugin.id, value, Object.hasOwn(data.plugins, plugin.id)));
      notice("Настройки " + (interpreter ? "интерпретатора" : "плагина") + " «" + plugin.name + "» сохранены.");
    });
  }
  function stopLogPolling() {
    logGeneration += 1;
    if (logTimer !== null) { clearTimeout(logTimer); logTimer = null; }
    logs.loading = false;
  }
  function renderLogs() {
    const generation = logGeneration;
    const current = () => state.data !== null && state.view === "logs" && generation === logGeneration;
    const page = $("#page");
    const refreshButton = button("Обновить", "button secondary", () => load());
    page.append(element("div", { class: "page-heading" }, [element("div", {}, [element("h1", { text: "Логи" }), element("p", { text: "События текущего запуска Hookbox и предупреждения о подстановке параметров." })]), refreshButton]));
    const level = selectField("Уровень", [["ALL", "Все уровни"], ["DEBUG", "Отладка"], ["INFO", "Информация"], ["WARNING", "Предупреждения"], ["ERROR", "Ошибки"], ["CRITICAL", "Критические"]], logs.level);
    const query = inputField("Поиск в логах", { type: "search", value: logs.query, placeholder: "Сообщение или источник…" });
    const auto = checkbox("Обновлять каждые 5 секунд", logs.auto);
    const status = element("p", { class: "help", role: "status", "aria-live": "polite" });
    const rows = element("div");
    page.append(element("section", { class: "panel log-panel" }, [element("div", { class: "log-toolbar" }, [level.node, query.node, auto.node]), status, rows]));
    page.append(element("p", { class: "below-note", text: "Показаны последние 200 записей из буфера на 1000 событий. История хранится в памяти и очищается при перезапуске сервера. Значения payload и текст выражений не добавляются в предупреждения шаблонизатора." }));
    function draw() {
      const entries = F.filterLogs(logs.entries, logs.level, logs.query);
      refreshButton.disabled = logs.loading;
      status.textContent = logs.error || (logs.loading ? "Загружаем журнал…" : "Показано записей: " + entries.length + " из " + logs.entries.length + ".");
      status.className = logs.error ? "notice error form-notice" : "help";
      if (!entries.length) rows.replaceChildren(empty(logs.error ? "Журнал недоступен" : "Записей пока нет", logs.error ? "Проверьте соединение и нажмите «Обновить»." : "Измените фильтр или дождитесь новых событий."));
      else rows.replaceChildren(table(["Время UTC", "Уровень", "Источник", "Сообщение"], entries.map(entry => element("tr", {}, [
        element("td", { class: "log-time", text: entry.timestamp }),
        element("td", {}, element("span", { class: "log-level " + (["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"].includes(entry.level) ? entry.level.toLowerCase() : ""), text: entry.level })),
        element("td", { class: "log-source", text: entry.logger }),
        element("td", {}, element("pre", { class: "log-message", text: entry.message })),
      ]))));
    }
    function schedule() {
      if (logTimer !== null) { clearTimeout(logTimer); logTimer = null; }
      if (logs.auto && current()) logTimer = setTimeout(() => { logTimer = null; void load(); }, 5000);
    }
    async function load() {
      if (!current() || logs.loading) return;
      logs.loading = true; logs.error = ""; draw();
      try {
        const result = await api("/logs?limit=200");
        if (!current()) return;
        if (!Array.isArray(result.entries) || result.entries.some(entry => !entry || ![entry.timestamp, entry.level, entry.logger, entry.message].every(value => typeof value === "string"))) throw new Error("Сервер вернул некорректный журнал.");
        logs.entries = result.entries.slice(-200);
      } catch (error) { if (current()) logs.error = error.message; }
      finally { if (current()) { logs.loading = false; draw(); schedule(); } }
    }
    level.input.addEventListener("change", () => { logs.level = level.input.value; draw(); });
    query.input.addEventListener("input", () => { logs.query = query.input.value; draw(); });
    auto.input.addEventListener("change", () => { logs.auto = auto.input.checked; schedule(); });
    draw(); void load();
  }
  function renderServer() {
    const general = state.data.general;
    const page = $("#page");
    page.append(pageHeading("Сервер", "Параметры запуска Hookbox и безопасность панели управления."));
    const list = element("dl", { class: "settings-list" });
    const rows = [
      ["Адрес прослушивания", (general.host || "127.0.0.1") + ":" + (general.port || 8080)],
      ["Публичный URL", general.url || "Не задан"],
      ["Адрес панели (origin)", general.admin_origin || "Адрес текущего сервиса"],
      ["TLS", general.ssl ? "Включён" : "Не настроен в Hookbox"],
      ["База данных", general.database_path || "data/hookbox.sqlite3"],
      ["Журналирование", general.log_level || "info"],
      ["Лимит тела запроса", (general.max_body_bytes || 1048576).toLocaleString("ru") + " байт"],
      ["Ожидание тела", (general.body_timeout_seconds || 30) + " сек."],
      ["Параллельных вызовов", general.max_concurrent_requests || 8],
    ];
    for (const [label, value] of rows) list.append(element("div", { class: "settings-item" }, [element("dt", { text: label }), element("dd", { text: value })]));
    page.append(element("div", { class: "settings-grid" }, [
      element("section", { class: "panel settings-card" }, [element("h2", { text: "Параметры сервера" }), list]),
      element("div", {}, [element("section", { class: "panel settings-card" }, [element("h2", { text: "Пароль администратора" }), element("p", { class: "muted small", text: "Отдельный пароль для входа в эту панель. После смены все текущие сессии будут завершены." }), button("Сменить пароль", "button secondary", changePassword)]), element("p", { class: "below-note" }, [element("span", { text: "ⓘ", "aria-hidden": "true" }), "Параметры запуска задаются в секции general файла YAML. Для их изменения нужен перезапуск сервиса. Хуки и доступ редактируются здесь и хранятся в SQLite."])]),
    ]));
  }
  function changePassword() {
    let read;
    modal("Сменить пароль", body => {
      const current = inputField("Текущий пароль", { type: "password", autocomplete: "current-password", required: true, maxlength: "1024" });
      const password = inputField("Новый пароль", { type: "password", autocomplete: "new-password", required: true, minlength: "12", maxlength: "1024" }, "Не менее 12 символов.");
      const confirmation = inputField("Повторите новый пароль", { type: "password", autocomplete: "new-password", required: true, minlength: "12", maxlength: "1024" });
      body.append(current.node, password.node, confirmation.node);
      read = () => {
        if (password.input.value !== confirmation.input.value) throw new Error("Новые пароли не совпадают.");
        return { current_password: current.input.value, new_password: password.input.value };
      };
    }, async () => {
      await api("/password", { method: "POST", body: read() });
      return () => showLogin("Пароль изменён. Войдите с новым паролем.");
    }, "Изменить пароль");
  }
  async function initialize() {
    try {
      const session = await api("/session"); state.csrf = session.csrf;
      await showApp();
    } catch (error) { showLogin(error.status === 401 ? "" : error.message); }
  }
  initialize();
})();
