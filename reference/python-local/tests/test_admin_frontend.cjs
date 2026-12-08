"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const forms = require("../hookbox/static/app.js");

function command(overrides = {}) {
  return { type: "command", executable: "C:/Program Files/Python/python.exe", args: ["script.py"], cwd: "", env: "", stdin_from_payload: true, timeout_seconds: "30", max_output_bytes: "65536", ...overrides };
}
function http(overrides = {}) {
  return { type: "http", url: "https://service.example/api", method: "POST", headers: "", body_mode: "none", body: "", timeout_seconds: "5.5", max_output_bytes: "4096", ...overrides };
}

test("command arguments preserve spaces, quotes, empty strings and shell syntax literally", () => {
  const args = ["script path.py", "", 'a"b', "$(whoami)", "one two", "C:\\path with spaces\\", "line one\nline two"];
  const result = forms.action(command({ args }));
  assert.deepEqual(result.command, ["C:/Program Files/Python/python.exe", ...args]);
  assert.equal(result.stdin_from_payload, true);
  assert.equal(result.timeout_seconds, 30);
  assert.equal(result.max_output_bytes, 65536);
  assert.equal(Object.hasOwn(result, "cwd"), false);
});

test("command action writes working directory, environment and disabled stdin", () => {
  const result = forms.action(command({ cwd: "scripts", env: "PYTHONIOENCODING=utf-8\nSECRET=one=two\nEMPTY=", stdin_from_payload: false }));
  assert.equal(result.cwd, "scripts");
  assert.deepEqual(result.env, { PYTHONIOENCODING: "utf-8", SECRET: "one=two", EMPTY: "" });
  assert.equal(result.stdin_from_payload, false);
});

test("command executable is required", () => assert.throws(() => forms.action(command({ executable: "   " })), /исполняемый/));

test("JSON environment editor preserves multiline values", () => {
  const env = { PRIVATE_KEY: "line1\nline2\r\n", EMPTY: "", NUMERIC: "123" };
  assert.deepEqual(forms.action(command({ env_mode: "json", env: JSON.stringify(env) })).env, env);
});

test("JSON environment editor rejects invalid documents and non-string values", () => {
  for (const env of ["not json", "[]", "null", "123", "{}garbage", '{"KEY":1}', '{"KEY":null}']) assert.throws(() => forms.environment(env, "json"));
});

test("HTTP body absent remains absent after editing", () => {
  const result = forms.action(http());
  assert.equal(Object.hasOwn(result, "body"), false);
  assert.equal(Object.hasOwn(result, "forward_payload"), false);
  assert.equal(result.timeout_seconds, 5.5);
});

test("HTTP explicit JSON null remains distinct from omitted body", () => {
  const result = forms.action(http({ body_mode: "json", body: "null" }));
  assert.equal(Object.hasOwn(result, "body"), true);
  assert.equal(result.body, null);
  assert.equal(Object.hasOwn(result, "forward_payload"), false);
});

test("forwarded HTTP payload never carries a conflicting fixed body", () => {
  const result = forms.action(http({ body_mode: "forward", body: '{"stale":true}' }));
  assert.equal(result.forward_payload, true);
  assert.equal(Object.hasOwn(result, "body"), false);
});

test("HTTP action preserves method, configured headers and JSON values", () => {
  const result = forms.action(http({ method: "PATCH", headers: "Authorization=Bearer secret=\nX-Header=a=b", body_mode: "json", body: '{"enabled":false,"count":0,"values":[null,"<img src=x>"]}' }));
  assert.equal(result.method, "PATCH");
  assert.deepEqual(result.headers, { Authorization: "Bearer secret=", "X-Header": "a=b" });
  assert.deepEqual(result.body, { enabled: false, count: 0, values: [null, "<img src=x>"] });
});

test("invalid fixed JSON is reported before sending the form", () => assert.throws(() => forms.action(http({ body_mode: "json", body: "{oops" })), /корректный JSON/));

for (const timeout of ["", "0", "-1", "Infinity", "bad"]) {
  test("timeout rejects invalid value " + JSON.stringify(timeout), () => assert.throws(() => forms.action(http({ timeout_seconds: timeout })), /Таймаут/));
}
for (const bytes of ["0", "-1", "1.5", "NaN", "9007199254740992"]) {
  test("byte limit rejects invalid value " + JSON.stringify(bytes), () => assert.throws(() => forms.action(http({ max_output_bytes: bytes })), /Лимит ответа/));
}

test("unknown action/body types fail explicitly", () => {
  assert.throws(() => forms.action(http({ type: "shell" })), /тип действия/);
  assert.throws(() => forms.action(http({ body_mode: "yaml" })), /режим тела/);
});

test("group editor trims comma-separated names and supports empty membership", () => {
  assert.deepEqual(forms.names("maintenance, releases, group_1, 2.test"), ["maintenance", "releases", "group_1", "2.test"]);
  assert.deepEqual(forms.names(" , "), []);
});

test("group editor rejects duplicate, wildcard and malformed names", () => {
  assert.throws(() => forms.names("one,one"), /повторяться/);
  for (const name of ["*", "bad group", "../group", "_group", "группа"]) assert.throws(() => forms.names(name), /именах групп/);
});

test("pair editor retains equal signs and value whitespace", () => {
  assert.deepEqual(forms.pairs("  NAME =  a=b  \r\n\r\nX="), { NAME: "  a=b  ", X: "" });
  assert.equal(forms.formatPairs({ A: "one=two", B: "" }), "A=one=two\nB=");
});

test("pair editor rejects malformed and duplicate keys", () => {
  for (const value of ["without-equals", "=empty", "  =empty", "A=1\nA=2"]) assert.throws(() => forms.pairs(value));
});

test("pair editor treats prototype-like names as own data properties", () => {
  const result = forms.pairs("__proto__=value\nconstructor=literal");
  assert.equal(Object.hasOwn(result, "__proto__"), true);
  assert.equal(result.__proto__, "value");
  assert.equal(result.constructor, "literal");
  assert.equal(Object.getPrototypeOf(result), Object.prototype);
});

test("catalog normalization accepts omitted defaults without mutating response", () => {
  const original = { revision: 3, webhook: { echo: { actions: [] } }, security: {} };
  const result = forms.catalog(original);
  assert.deepEqual(result.security, { roles: {}, users: {}, tokens: {} });
  result.webhook.echo.actions.push({ type: "command" });
  assert.deepEqual(original.webhook.echo.actions, []);
  assert.deepEqual(original.security, {});
});

test("configuration save includes revision and catalog but no server settings", () => {
  const result = forms.payload(forms.catalog({ revision: 42, general: { port: 8000 }, webhook: {}, security: {} }));
  assert.deepEqual(Object.keys(result), ["revision", "webhook", "security", "plugins"]);
  assert.equal(result.revision, 42);
});

test("new records cannot overwrite an existing item", () => {
  const data = forms.catalog({ webhook: { echo: { actions: [] } } });
  assert.throws(() => forms.assign(data, "webhook", "echo", { actions: ["replacement"] }), /уже существует/);
  assert.deepEqual(data.webhook.echo.actions, []);
});

test("conflict retry cannot recreate a record deleted in another browser", () => {
  const data = forms.catalog({});
  for (const collection of ["webhook", "roles", "users", "tokens"]) assert.throws(() => forms.assign(data, collection, "removed", {}, true), /уже удалена/);
});

test("token editing rejects replaced credentials after conflict reload without changing data", () => {
  const data = forms.catalog({ security: { tokens: { ci: { user: "alice", sha256: "new-hash", roles: ["new-role"] } } } });
  assert.throws(() => forms.assign(data, "tokens", "ci", { user: "alice", sha256: "stale-hash", roles: [], enabled: false }, true), /токен уже заменён/);
  assert.equal(data.security.tokens.ci.sha256, "new-hash");
  assert.deepEqual(data.security.tokens.ci.roles, ["new-role"]);
  assert.equal(Object.hasOwn(data.security.tokens.ci, "enabled"), false);
});

test("token editing updates settings only while identity is unchanged", () => {
  const data = forms.catalog({ security: { tokens: { ci: { user: "alice", sha256: "same-hash", roles: ["old-role"] } } } });
  forms.assign(data, "tokens", "ci", { user: "alice", sha256: "same-hash", roles: [], enabled: false }, true);
  assert.deepEqual(data.security.tokens.ci, { user: "alice", sha256: "same-hash", roles: [], enabled: false });
});

test("token editing rejects a concurrent change of owner", () => {
  const data = forms.catalog({ security: { tokens: { ci: { user: "bob", sha256: "new-hash" } } } });
  assert.throws(() => forms.assign(data, "tokens", "ci", { user: "alice" }, true), /Пользователь.*изменён/);
  assert.equal(data.security.tokens.ci.user, "bob");
});

test("HTML name pattern is valid under browser Unicode v semantics", () => {
  const pattern = new RegExp("^(?:" + forms.namePattern + ")$", "v");
  for (const value of ["a", "123", "a-b", "a_b", "a.b"]) assert.equal(pattern.test(value), true);
  for (const value of ["", "_abc", "../abc", "a b", "a/b", "группа"]) assert.equal(pattern.test(value), false);
});

test("role choices derive unique groups from enabled and disabled hooks", () => {
  const result = forms.groups({ webhook: { one: { groups: ["z", "a"] }, two: { groups: ["a", "disabled"], enabled: false }, three: {} } });
  assert.deepEqual(result, ["a", "disabled", "z"]);
});

test("omitted enabled flags remain enabled in counts and forms", () => {
  assert.equal(forms.enabled({}), true);
  assert.equal(forms.enabled({ enabled: true }), true);
  assert.equal(forms.enabled({ enabled: false }), false);
});

test("token scope distinguishes inherited, explicit empty and restricted roles", () => {
  assert.equal(forms.tokenRoles({}), "Все роли пользователя");
  assert.equal(forms.tokenRoles({ roles: null }), "Все роли пользователя");
  assert.equal(forms.tokenRoles({ roles: [] }), "Без прав");
  assert.equal(forms.tokenRoles({ roles: ["echo", "deploy"] }), "echo, deploy");
});

test("validation errors expose locations and messages but not input values", () => {
  const error = [{ loc: ["webhook", "echo", "actions", 0], msg: "Value error", input: { password: "private" } }];
  assert.equal(forms.detail(error), "webhook.echo.actions.0: Value error");
  assert.doesNotMatch(forms.detail(error), /private/);
  assert.equal(forms.detail("Safe error"), "Safe error");
  assert.equal(forms.detail({ password: "private" }).includes("private"), false);
});

function powershell(overrides = {}) {
  return { type: "plugin", plugin: "powershell", enabled: true, version: "ps7", script_path: "scripts/deploy.ps1", parameters: [], cwd: "", stdin_from_payload: false, timeout_seconds: "30", max_output_bytes: "65536", ...overrides };
}

test("PowerShell editor serializes a plugin action with literal named parameters", () => {
  const parameters = [{ name: " Environment ", value: "prod with spaces" }, { name: "Secret", value: '$(whoami); & "a"\nnext line' }, { name: "Empty", value: "" }];
  const result = forms.action(powershell({ parameters, cwd: "work", stdin_from_payload: true, enabled: false }));
  assert.deepEqual(result, { type: "plugin", plugin: "powershell", enabled: false, timeout_seconds: 30, max_output_bytes: 65536, settings: { version: "ps7", script_path: "scripts/deploy.ps1", parameters: [{ name: "Environment", value: "prod with spaces" }, parameters[1], parameters[2]], cwd: "work", stdin_from_payload: true } });
  assert.equal(parameters[0].name, " Environment ");
});

test("PowerShell editor leaves default cwd and stdin explicit and preserves removed version IDs", () => {
  const result = forms.action(powershell({ version: "removed-version" }));
  assert.equal(result.settings.cwd, null);
  assert.equal(result.settings.stdin_from_payload, false);
  assert.equal(result.settings.version, "removed-version");
});

test("PowerShell editor requires a script file and a selected version", () => {
  for (const path of ["", "  ", "script.exe", "script.ps1.bat"]) assert.throws(() => forms.action(powershell({ script_path: path })), /скрипта/);
  assert.throws(() => forms.action(powershell({ version: "" })), /версию PowerShell/);
  assert.equal(forms.action(powershell({ script_path: "Deploy.PS1" })).settings.script_path, "Deploy.PS1");
});

test("PowerShell parameter rows reject malformed names, duplicate names and NUL values", () => {
  for (const name of ["", "-Name", "Name:evil", "1Name", "Name Other", "$(whoami)"]) assert.throws(() => forms.parameters([{ name, value: "text" }]), /Имя параметра/);
  assert.throws(() => forms.parameters([{ name: "Name", value: "one" }, { name: "name", value: "two" }]), /повторяться/);
  assert.throws(() => forms.parameters([{ name: "Name", value: "a\0b" }]), /NUL/);
  assert.throws(() => forms.parameters([{ name: "Name", value: 123 }]), /строкой/);
  assert.deepEqual(forms.parameters([{ name: "_under_score123", value: "" }]), [{ name: "_under_score123", value: "" }]);
});

test("plugin settings serialize multiple PowerShell versions, argv and default directory", () => {
  const draft = { enabled: true, versions: [{ id: " ps7 ", name: " PowerShell 7 ", executable: " C:\\Program Files\\PowerShell\\7\\pwsh.exe ", output_encoding: "utf-8" }, { id: "ps5", name: "Windows PowerShell", executable: "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", output_encoding: "cp866" }], arguments: "-NoProfile\r\n-NonInteractive\n\n-ExecutionPolicy\nRemoteSigned", cwd: " work " };
  const value = forms.powershellPlugin(draft);
  assert.equal(value.enabled, true);
  assert.deepEqual(value.settings.versions[0], { id: "ps7", name: "PowerShell 7", executable: "C:\\Program Files\\PowerShell\\7\\pwsh.exe", output_encoding: "utf-8" });
  assert.equal(value.settings.versions[1].output_encoding, "cp866");
  assert.deepEqual(value.settings.arguments, ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned"]);
  assert.equal(value.settings.cwd, "work");
  assert.equal(draft.versions[0].id, " ps7 ");
});

test("PowerShell plugin settings accept POSIX executables, empty host argv and disabled empty setup", () => {
  const result = forms.powershellPlugin({ enabled: false, versions: [{ id: "pwsh", name: "Linux", executable: "/usr/bin/pwsh" }], arguments: "", cwd: "" });
  assert.equal(result.settings.versions[0].output_encoding, "utf-8");
  assert.deepEqual(result.settings.arguments, []);
  assert.equal(result.settings.cwd, null);
  assert.deepEqual(forms.powershellPlugin({ enabled: false, versions: [], arguments: "", cwd: "" }).settings.versions, []);
});

test("PowerShell version settings reject duplicate IDs, relative executables and unsupported encodings", () => {
  const row = { id: "ps7", name: "PowerShell 7", executable: "/usr/bin/pwsh" };
  const draft = { enabled: false, versions: [row], arguments: "", cwd: "" };
  assert.throws(() => forms.powershellPlugin({ ...draft, versions: [row, row] }), /уникальный/);
  assert.throws(() => forms.powershellPlugin({ ...draft, versions: [row, { ...row, id: "PS7" }] }), /уникальный/);
  for (const change of [{ id: "../ps" }, { name: "" }, { executable: "pwsh.exe" }, { executable: "C:pwsh.exe" }, { output_encoding: "utf-16" }]) assert.throws(() => forms.powershellPlugin({ ...draft, versions: [{ ...row, ...change }] }));
});

test("plugin catalog defaults never enable a plugin implicitly", () => {
  const data = forms.catalog({});
  assert.deepEqual(data.plugins, {});
  assert.deepEqual(data.plugin_catalog, []);
  assert.equal(forms.pluginEnabled(data, "powershell"), false);
  assert.equal(forms.pluginEnabled({ plugins: { powershell: {} } }, "powershell"), false);
});

test("catalog roundtrip retains plugin settings while excluding metadata and server settings from writes", () => {
  const original = { revision: 12, plugins: { powershell: { enabled: false, settings: { versions: [{ id: "ps7" }] } } }, plugin_catalog: [{ id: "powershell", name: "PowerShell" }], general: { port: 8080 } };
  const data = forms.catalog(original);
  const value = forms.payload(data);
  assert.deepEqual(value.plugins, original.plugins);
  assert.equal(Object.hasOwn(value, "plugin_catalog"), false);
  assert.equal(Object.hasOwn(value, "general"), false);
  data.plugins.powershell.settings.versions[0].id = "changed";
  assert.equal(original.plugins.powershell.settings.versions[0].id, "ps7");
});

test("effective plugin action state marks disabled actions without changing their saved enabled flag", () => {
  const action = { type: "plugin", plugin: "powershell", enabled: true, settings: { version: "ps7" } };
  const data = forms.catalog({ plugins: { powershell: { enabled: false } } });
  assert.deepEqual(forms.actionState(data, action), { enabled: false, reason: "Интерпретатор выключен" });
  assert.equal(action.enabled, true);
  data.plugins.powershell.enabled = true;
  assert.deepEqual(forms.actionState(data, action), { enabled: true, reason: "" });
  assert.deepEqual(forms.actionState(data, { ...action, enabled: false }), { enabled: false, reason: "Действие выключено" });
  assert.equal(forms.actionState(data, { type: "command" }).enabled, true);
  assert.equal(forms.actionState(data, { type: "http" }).enabled, true);
  assert.equal(forms.actionState(data, { type: "plugin", plugin: "unconfigured" }).enabled, false);
});

test("action labels use installed plugin metadata and preserve unavailable plugin identities", () => {
  const data = { plugin_catalog: [{ id: "future", action_name: "Новое действие" }] };
  assert.equal(forms.actionLabel(data, { type: "plugin", plugin: "future" }), "Новое действие");
  assert.equal(forms.actionLabel(data, { type: "plugin", plugin: "powershell" }), "Скрипт PowerShell");
  assert.equal(forms.actionLabel(data, { type: "plugin", plugin: "unavailable" }), "unavailable");
});

test("future plugin editor retains generic settings and enable state", () => {
  const settings = { argv: ["literal", ""], nested: { value: 123 } };
  const result = forms.action({ type: "plugin", plugin: "future", settings, enabled: false, timeout_seconds: "4", max_output_bytes: "1024" });
  assert.deepEqual(result.settings, settings);
  assert.equal(result.enabled, false);
  result.settings.nested.value = 999;
  assert.equal(settings.nested.value, 123);
});

test("plugin settings assignment uses its own collection and supports the first configuration", () => {
  const data = forms.catalog({});
  forms.assign(data, "plugins", "powershell", { enabled: false, settings: {} });
  assert.deepEqual(data.plugins.powershell, { enabled: false, settings: {} });
  forms.assign(data, "plugins", "powershell", { enabled: true, settings: {} }, true);
  assert.equal(data.plugins.powershell.enabled, true);
  assert.deepEqual(data.security, { roles: {}, users: {}, tokens: {} });
});

// Exercise real event handlers without adding a DOM or browser dependency.
async function adminUI(seed, discovery = async () => ({ status: 200, ok: true, json: async () => ({ versions: [] }) }), harness = {}) {
  class DOMNode {
    constructor(tag) { this.tag = tag; this.children = []; this.listeners = {}; this.attributes = {}; this.dataset = {}; this.className = ""; this.value = ""; this._text = ""; this.open = false; }
    set textContent(value) { this._text = String(value); this.children = []; }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
    append(...children) {
      for (const child of children) { child.remove(); child.parent = this; this.children.push(child); }
    }
    remove() { if (this.parent) { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; } }
    replaceChildren(...children) { for (const child of this.children) child.parent = null; this.children = []; this._text = ""; this.append(...children); }
    setAttribute(key, value) { this.attributes[key] = value; if (key.startsWith("data-")) this.dataset[key.slice(5)] = value; }
    removeAttribute(key) { delete this.attributes[key]; }
    addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
    async fire(type) { for (const listener of this.listeners[type] || []) await listener({ preventDefault() {} }); }
    showModal() { this.open = true; }
    close() { this.open = false; }
    focus() {}
    get classList() {
      const node = this;
      return {
        toggle(name, force) { const values = new Set(node.className.split(" ").filter(Boolean)); const add = force === undefined ? !values.has(name) : force; if (add) values.add(name); else values.delete(name); node.className = [...values].join(" "); },
        remove(name) { this.toggle(name, false); },
      };
    }
  }
  const nodes = new Map();
  const get = selector => { if (!nodes.has(selector)) nodes.set(selector, new DOMNode(selector)); return nodes.get(selector); };
  const nav = ["hooks", "access", "interpreters", "plugins", "logs", "server"].map(view => { const node = new DOMNode("button"); node.dataset.view = view; return node; });
  const document = {
    activeElement: null,
    querySelector: get,
    querySelectorAll: selector => selector === "[data-view]" ? nav : [],
    createElement: tag => new DOMNode(tag),
    createTextNode: text => { const node = new DOMNode("#text"); node.textContent = text; return node; },
  };
  const writes = [];
  const discoveries = [];
  const logReads = [];
  let current = structuredClone(seed);
  vm.runInNewContext(fs.readFileSync(require.resolve("../hookbox/static/app.js"), "utf8"), {
    document, Node: DOMNode, structuredClone, URL, setTimeout: harness.setTimeout || setTimeout, clearTimeout: harness.clearTimeout || clearTimeout,
    fetch: async (path, options = {}) => {
      if (path.endsWith("/session")) return { status: 200, ok: true, json: async () => ({ csrf: "csrf-test" }) };
      if (/^\/admin\/api\/interpreters\/(?:powershell|python)\/discover$/.test(path)) { discoveries.push({ ...options, path }); return discovery(path); }
      if (path === "/admin/api/logs?limit=200") { logReads.push(options); return harness.logs ? harness.logs() : { status: 200, ok: true, json: async () => ({ entries: [], last_id: 0, capacity: 1000 }) }; }
      assert.equal(path, "/admin/api/config");
      if (options.method === "PUT") { const body = JSON.parse(options.body); writes.push(body); current = { ...current, ...body, revision: body.revision + 1 }; }
      return { status: 200, ok: true, json: async () => structuredClone(current) };
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  function all(node) { return [node, ...node.children.flatMap(all)]; }
  function findButton(node, text) { const button = all(node).find(item => item.tag === "button" && item.textContent === text); assert.ok(button, "button exists: " + text); return button; }
  function field(node, title) {
    const label = all(node).find(item => item.tag === "label" && item.children.some(child => child.tag === "span" && child._text === title));
    assert.ok(label, "field exists: " + title);
    return label.children.find(child => ["input", "select", "textarea"].includes(child.tag));
  }
  return { get, nav, writes, discoveries, logReads, all, findButton, field };
}

test("template flag stays omitted for legacy serializers and explicit for enabled actions", () => {
  assert.equal(Object.hasOwn(forms.action(command()), "templates_enabled"), false);
  assert.equal(forms.action(command({ templates_enabled: true })).templates_enabled, true);
  assert.equal(forms.action(command({ templates_enabled: false })).templates_enabled, false);
});

test("template text survives path, parameter, environment and vCenter form serialization", () => {
  const ps = forms.action(powershell({ script_path: "{{ payload['a/b'] }}", parameters: [{ name: "{{ payload.parameter }}", value: "{{ broken(" }], templates_enabled: true }));
  assert.equal(ps.settings.script_path, "{{ payload['a/b'] }}");
  assert.equal(ps.settings.parameters[0].name, "{{ payload.parameter }}");
  assert.equal(ps.settings.parameters[0].value, "{{ broken(");
  assert.equal(forms.action(python({ script_path: "{{ payload.script }}", arguments: ["{{ payload.value }}"] })).settings.script_path, "{{ payload.script }}");
  assert.deepEqual(forms.pairs("{{ payload['a=b'] }}={{ payload.value }}"), { "{{ payload['a=b'] }}": "{{ payload.value }}" });
  const settings = forms.pythonPlugin({ enabled: false, versions: [{ id: "py", name: "Dynamic", executable: "{{ payload.exe }}" }], arguments: "{{ payload.option }}", cwd: "{{ payload.cwd }}", env: "{{ payload.key }}={{ payload.value }}" });
  assert.equal(settings.settings.versions[0].executable, "{{ payload.exe }}");
  assert.deepEqual(settings.settings.env, { "{{ payload.key }}": "{{ payload.value }}" });
  const vc = forms.vspherePlugin({ enabled: false, vcenters: [{ id: "vc", name: "Dynamic", url: "{{ payload.url }}", username: "{{ payload.username }}", password: "{{ payload.password }}" }] });
  assert.equal(vc.settings.vcenters[0].url, "{{ payload.url }}");
  assert.equal(vc.settings.vcenters[0].password, "{{ payload.password }}");
});

test("existing action offers opt-in and native URL input accepts a template", async () => {
  const seed = uiSeed();
  seed.webhook = { send: { actions: [{ type: "http", url: "https://old.test" }] } };
  const ui = await adminUI(seed);
  await ui.findButton(ui.get("#page"), "Изменить").fire("click");
  const body = ui.get("#editor-body");
  assert.equal(ui.field(body, "Подстановка из payload").checked, false);
  assert.equal(ui.field(body, "URL запроса").attributes.type, "text");
  ui.field(body, "Подстановка из payload").checked = true;
  ui.field(body, "URL запроса").value = "https://{{ payload.host }}/{{ payload.path | urlencode }}";
  assert.match(body.textContent, /ошибочное выражение заменяется пустой строкой/);
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].webhook.send.actions[0].templates_enabled, true);
  assert.equal(ui.writes[0].webhook.send.actions[0].url, "https://{{ payload.host }}/{{ payload.path | urlencode }}");
});

test("new actions enable templates while old actions remain literal until selected", async () => {
  const ui = await adminUI(uiSeed());
  await ui.findButton(ui.get("#page"), "+  Создать вебхук").fire("click");
  assert.equal(ui.field(ui.get("#editor-body"), "Подстановка из payload").checked, true);
  await ui.get("#editor-cancel").fire("click");
  await ui.findButton(ui.get("#page"), "Изменить").fire("click");
  assert.equal(ui.field(ui.get("#editor-body"), "Подстановка из payload").checked, false);
});

test("log filtering compares levels and searches logger or message without mutating entries", () => {
  const entries = [{ level: "WARNING", logger: "hookbox.templating", message: "missing value" }, { level: "INFO", logger: "hookbox", message: "done" }];
  assert.deepEqual(forms.filterLogs(entries, "WARNING", "TEMPLATING"), [entries[0]]);
  assert.deepEqual(forms.filterLogs(entries, "ALL", "done"), [entries[1]]);
  assert.deepEqual(forms.filterLogs(entries, "ERROR"), []);
  assert.equal(entries.length, 2);
});

function logReply(entries) { return { status: 200, ok: true, json: async () => ({ entries, last_id: entries.length, capacity: 1000 }) }; }
const logEntries = [
  { id: 1, timestamp: "2026-11-11T12:00:00Z", level: "WARNING", logger: "hookbox.templating", message: "<img src=x onerror=bad> missing value" },
  { id: 2, timestamp: "2026-11-11T12:00:01Z", level: "INFO", logger: "hookbox", message: "Action completed" },
];

test("logs view reads authenticated API, renders text, filters and refreshes without saving", async () => {
  const ui = await adminUI(uiSeed(), undefined, { logs: async () => logReply(logEntries) });
  await ui.nav.find(node => node.dataset.view === "logs").fire("click");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.logReads.length, 1);
  assert.equal(ui.logReads[0].credentials, "same-origin");
  assert.match(ui.get("#page").textContent, /<img src=x onerror=bad>/);
  assert.equal(ui.all(ui.get("#page")).some(node => node.tag === "img"), false);
  ui.field(ui.get("#page"), "Уровень").value = "WARNING";
  await ui.field(ui.get("#page"), "Уровень").fire("change");
  assert.doesNotMatch(ui.get("#page").textContent, /Action completed/);
  ui.field(ui.get("#page"), "Поиск в логах").value = "nothing";
  await ui.field(ui.get("#page"), "Поиск в логах").fire("input");
  assert.match(ui.get("#page").textContent, /Записей пока нет/);
  await ui.findButton(ui.get("#page"), "Обновить").fire("click");
  assert.equal(ui.logReads.length, 2);
  assert.equal(ui.writes.length, 0);
});

test("failed log loading can be retried and a late response cannot replace another page", async () => {
  let calls = 0;
  let resolveRead;
  const ui = await adminUI(uiSeed(), undefined, { logs: async () => {
    if (++calls === 1) return { status: 503, ok: false, json: async () => ({ detail: "Log unavailable" }) };
    return new Promise(resolve => { resolveRead = resolve; });
  } });
  await ui.nav.find(node => node.dataset.view === "logs").fire("click");
  await new Promise(resolve => setImmediate(resolve));
  assert.match(ui.get("#page").textContent, /Log unavailable/);
  const loading = ui.findButton(ui.get("#page"), "Обновить").fire("click");
  await ui.nav.find(node => node.dataset.view === "hooks").fire("click");
  resolveRead(logReply(logEntries));
  await loading;
  assert.equal(ui.get("#current-section").textContent, "Вебхуки");
  assert.doesNotMatch(ui.get("#page").textContent, /<img src=x/);
});

test("log auto-refresh is optional, bounded to one timer and stops on navigation", async () => {
  const timers = new Map();
  let sequence = 0;
  const ui = await adminUI(uiSeed(), undefined, {
    logs: async () => logReply(logEntries),
    setTimeout: (callback, interval) => { assert.equal(interval, 5000); timers.set(++sequence, callback); return sequence; },
    clearTimeout: identifier => timers.delete(identifier),
  });
  await ui.nav.find(node => node.dataset.view === "logs").fire("click");
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(timers.size, 0);
  ui.field(ui.get("#page"), "Обновлять каждые 5 секунд").checked = true;
  await ui.field(ui.get("#page"), "Обновлять каждые 5 секунд").fire("change");
  assert.equal(timers.size, 1);
  await ui.findButton(ui.get("#page"), "Обновить").fire("click");
  assert.equal(timers.size, 1);
  await ui.nav.find(node => node.dataset.view === "hooks").fire("click");
  assert.equal(timers.size, 0);
});

function uiSeed() {
  return {
    revision: 7,
    webhook: { deploy: { actions: [{ type: "plugin", plugin: "powershell", enabled: true, settings: { version: "ps7", script_path: "scripts/deploy.ps1", parameters: [] } }] } },
    security: {},
    plugins: { powershell: { enabled: false, settings: { versions: [{ id: "ps7", name: "PowerShell 7", executable: "C:/Program Files/PowerShell/7/pwsh.exe" }], arguments: [] } } },
    plugin_catalog: [{ id: "powershell", name: "PowerShell", action_name: "Скрипт PowerShell", description: "Запуск скриптов .ps1" }],
  };
}

test("plugin menu opens settings, keeps literal argv and enables without altering actions", async () => {
  const ui = await adminUI(uiSeed());
  assert.match(ui.get("#page").textContent, /Скрипт PowerShell · интерпретатор выключен/);
  await ui.nav.find(node => node.dataset.view === "interpreters").fire("click");
  assert.match(ui.get("#page").textContent, /PowerShell/);
  assert.match(ui.get("#page").textContent, /действия.*отключены/);
  await ui.findButton(ui.get("#page"), "Настроить").fire("click");
  assert.equal(ui.get("#editor").open, true);
  const body = ui.get("#editor-body");
  assert.equal(ui.field(body, "Идентификатор").value, "ps7");
  assert.equal(ui.field(body, "Кодировка вывода").value, "utf-8");
  assert.equal(ui.field(body, "Общие аргументы PowerShell").value, "");
  ui.field(body, "Интерпретатор включён").checked = true;
  ui.field(body, "Общие аргументы PowerShell").value = "-NoProfile\n-NonInteractive";
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.get("#editor").open, false);
  assert.equal(ui.writes.length, 1);
  assert.equal(ui.writes[0].plugins.powershell.enabled, true);
  assert.deepEqual(ui.writes[0].plugins.powershell.settings.arguments, ["-NoProfile", "-NonInteractive"]);
  assert.deepEqual(ui.writes[0].webhook, uiSeed().webhook);
  assert.equal(Object.hasOwn(ui.writes[0], "plugin_catalog"), false);
});

test("PowerShell action UI adds name/value rows, saves literals and retains disabled plugin state", async () => {
  const ui = await adminUI(uiSeed());
  await ui.findButton(ui.get("#page"), "Изменить").fire("click");
  const body = ui.get("#editor-body");
  assert.match(body.textContent, /Интерпретатор выключен/);
  assert.equal(ui.field(body, "Тип действия").value, "plugin:powershell");
  assert.equal(ui.field(body, "Версия PowerShell").value, "ps7");
  await ui.findButton(body, "+ Добавить параметр").fire("click");
  ui.field(body, "Имя параметра").value = "Message";
  ui.field(body, "Значение").value = 'a b; $(whoami) "quoted"';
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes.length, 1);
  const action = ui.writes[0].webhook.deploy.actions[0];
  assert.deepEqual(action.settings.parameters, [{ name: "Message", value: 'a b; $(whoami) "quoted"' }]);
  assert.equal(action.settings.script_path, "scripts/deploy.ps1");
  assert.equal(action.enabled, true);
  assert.equal(ui.writes[0].plugins.powershell.enabled, false);
});

test("discovery preserves configured rows and deduplicates Windows path case and slashes", () => {
  const existing = [{ id: "mine", name: "My version", executable: "C:\\Program Files\\PowerShell\\7\\pwsh.exe", output_encoding: "cp1251" }];
  const found = [{ id: "ps7", name: "PowerShell 7", executable: "c:/program files/powershell/7/PWSH.EXE", output_encoding: "utf-8" }];
  const before = structuredClone(existing);
  assert.deepEqual(forms.discoveredVersions(existing, found), []);
  assert.deepEqual(existing, before);
});

test("discovery resolves ID collisions without changing action references or existing rows", () => {
  const existing = [{ id: "PS7", executable: "C:/manual/pwsh.exe" }];
  const found = [{ id: "ps7", name: "PowerShell 7", executable: "C:/installed/pwsh.exe" }, { id: "ps7", executable: "C:/other/pwsh.exe" }];
  const result = forms.discoveredVersions(existing, found);
  assert.deepEqual(result.map(item => item.id), ["ps7-2", "ps7-3"]);
  assert.deepEqual(forms.discoveredVersions([...existing, ...result], found), []);
  assert.equal(existing[0].id, "PS7");
  assert.equal(found[0].id, "ps7");
});

test("discovery keeps POSIX path case meaningful and rejects malformed candidates", () => {
  const found = [{ id: "pwsh", executable: "/opt/PowerShell/pwsh" }];
  assert.equal(forms.discoveredVersions([{ id: "manual", executable: "/opt/powershell/pwsh" }], found).length, 1);
  for (const candidate of [null, {}, { id: "bad id", executable: "/usr/bin/pwsh" }, { id: "ps", executable: "" }]) {
    assert.throws(() => forms.discoveredVersions([], [candidate]), /некорректный список/);
  }
});

function discoverySeed() {
  const seed = uiSeed();
  seed.plugin_catalog[0].can_discover = true;
  seed.plugins.powershell.settings.versions[0].name = "My configured PowerShell";
  seed.plugins.powershell.settings.versions[0].output_encoding = "cp1251";
  return seed;
}
const discoveryReply = versions => ({ status: 200, ok: true, json: async () => ({ versions }) });
const flushUI = () => new Promise(resolve => setImmediate(resolve));
async function openPluginSettings(ui) {
  await ui.nav.find(node => node.dataset.view === "interpreters").fire("click");
  await ui.findButton(ui.get("#page"), "Настроить").fire("click");
  await flushUI();
}
const versionCards = ui => ui.all(ui.get("#editor-body")).filter(node => node.className === "version-card");

test("opening settings auto-detects into unsaved form and keeps manual versions, codecs and action references", async () => {
  const found = [
    { id: "automatic", name: "PowerShell 7", executable: "c:\\PROGRAM FILES\\PowerShell\\7\\pwsh.exe", output_encoding: "utf-8" },
    { id: "ps7", name: "Windows PowerShell", executable: "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", output_encoding: "utf-8" },
  ];
  const ui = await adminUI(discoverySeed(), async () => discoveryReply(found));
  await openPluginSettings(ui);
  assert.equal(ui.discoveries.length, 1);
  assert.equal(ui.discoveries[0].method, undefined);
  assert.equal(ui.writes.length, 0);
  assert.equal(ui.field(ui.get("#editor-body"), "Интерпретатор включён").checked, false);
  let cards = versionCards(ui);
  assert.equal(cards.length, 2);
  assert.equal(ui.field(cards[0], "Идентификатор").value, "ps7");
  assert.equal(ui.field(cards[0], "Название в списке").value, "My configured PowerShell");
  assert.equal(ui.field(cards[0], "Кодировка вывода").value, "cp1251");
  assert.equal(ui.field(cards[1], "Идентификатор").value, "ps7-2");
  await ui.findButton(ui.get("#editor-body"), "Найти установленные версии").fire("click");
  assert.equal(versionCards(ui).length, 2);
  assert.match(ui.get("#editor-body").textContent, /уже есть в списке/);
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].plugins.powershell.enabled, false);
  assert.equal(ui.writes[0].plugins.powershell.settings.versions.length, 2);
  assert.deepEqual(ui.writes[0].webhook, uiSeed().webhook);
});

test("no discovery result still allows a manually configured version", async () => {
  const seed = discoverySeed(); seed.plugins.powershell.settings.versions = [];
  const ui = await adminUI(seed);
  await openPluginSettings(ui);
  assert.match(ui.get("#editor-body").textContent, /PowerShell не найден/);
  await ui.findButton(ui.get("#editor-body"), "+ Добавить версию").fire("click");
  const card = versionCards(ui)[0];
  ui.field(card, "Идентификатор").value = "portable";
  ui.field(card, "Название в списке").value = "Portable PowerShell";
  ui.field(card, "Путь к исполняемому файлу").value = "D:/Tools/pwsh.exe";
  await ui.get("#editor-form").fire("submit");
  assert.deepEqual(ui.writes[0].plugins.powershell.settings.versions, [{ id: "portable", name: "Portable PowerShell", executable: "D:/Tools/pwsh.exe", output_encoding: "utf-8" }]);
});

test("failed discovery has a retry and never blocks manual fields or saving", async () => {
  let calls = 0;
  const ui = await adminUI(discoverySeed(), async () => {
    if (++calls === 1) throw new Error("offline");
    return discoveryReply([{ id: "ps5", name: "Windows PowerShell", executable: "C:/Windows/powershell.exe" }]);
  });
  await openPluginSettings(ui);
  assert.match(ui.get("#editor-body").textContent, /Не удалось найти версии/);
  assert.match(ui.get("#editor-body").textContent, /добавить версию вручную/);
  assert.equal(ui.findButton(ui.get("#editor-body"), "Найти установленные версии").disabled, false);
  await ui.findButton(ui.get("#editor-body"), "Найти установленные версии").fire("click");
  assert.equal(versionCards(ui).length, 2);
  assert.match(ui.get("#editor-body").textContent, /Добавлено версий: 1/);
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].plugins.powershell.settings.versions.length, 2);
});

test("deleting an auto-detected version does not re-add it during save", async () => {
  const ui = await adminUI(discoverySeed(), async () => discoveryReply([{ id: "auto", name: "Auto", executable: "C:/Tools/pwsh.exe" }]));
  await openPluginSettings(ui);
  await ui.findButton(versionCards(ui)[1], "Удалить версию").fire("click");
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.discoveries.length, 1);
  assert.equal(ui.writes[0].plugins.powershell.settings.versions.length, 1);
});

test("late discovery result cannot alter a reopened editor", async () => {
  let resolveFirst;
  let calls = 0;
  const ui = await adminUI(discoverySeed(), () => ++calls === 1
    ? new Promise(resolve => { resolveFirst = resolve; }) : Promise.resolve(discoveryReply([])));
  await openPluginSettings(ui);
  assert.equal(ui.findButton(ui.get("#editor-body"), "Найти установленные версии").disabled, true);
  await ui.get("#editor-cancel").fire("click");
  await openPluginSettings(ui);
  resolveFirst(discoveryReply([{ id: "late", name: "Late result", executable: "C:/Late/pwsh.exe" }]));
  await flushUI();
  assert.equal(versionCards(ui).length, 1);
  assert.doesNotMatch(ui.get("#editor-body").textContent, /Late result/);
});

test("saving while discovery is pending ignores the late response", async () => {
  let finish;
  const ui = await adminUI(discoverySeed(), () => new Promise(resolve => { finish = resolve; }));
  await openPluginSettings(ui);
  await ui.get("#editor-form").fire("submit");
  finish(discoveryReply([{ id: "late", name: "Late", executable: "C:/Late/pwsh.exe" }]));
  await flushUI();
  assert.equal(ui.get("#editor").open, false);
  assert.equal(ui.writes.length, 1);
  assert.equal(ui.writes[0].plugins.powershell.settings.versions.length, 1);
});

function python(overrides = {}) {
  return { type: "plugin", plugin: "python", enabled: true, version: "project", script_path: "scripts/task.py", arguments: [], cwd: "", env: "", stdin_from_payload: false, timeout_seconds: "30", max_output_bytes: "65536", ...overrides };
}

test("interpreter categories separate runtime settings from action plugins and accept legacy metadata", () => {
  const data = { plugin_catalog: [{ id: "python", category: "interpreter" }, { id: "powershell" }, { id: "notification", category: "action" }] };
  assert.deepEqual(forms.providers(data, "interpreter").map(item => item.id), ["python", "powershell"]);
  assert.deepEqual(forms.providers(data, "action").map(item => item.id), ["notification"]);
  assert.equal(forms.isInterpreter({}, "python"), true);
  assert.equal(forms.isInterpreter({}, "unknown"), false);
  assert.equal(forms.actionLabel({}, { type: "plugin", plugin: "python" }), "Скрипт Python");
  assert.deepEqual(forms.actionState({}, python()), { enabled: false, reason: "Интерпретатор выключен" });
});

test("Python script serializer retains ordered literal argv, per-action env and stdin", () => {
  const args = ["", "one two", 'a "quoted" value', "--target", "$(whoami); & >", "Привет\nмир"];
  const result = forms.action(python({ arguments: args, cwd: " work ", env: "MODE=production\nEMPTY=", stdin_from_payload: true }));
  assert.deepEqual(result.settings, { version: "project", script_path: "scripts/task.py", arguments: args, cwd: "work", env: { MODE: "production", EMPTY: "" }, stdin_from_payload: true });
  assert.equal(result.plugin, "python");
  assert.equal(Object.hasOwn(result.settings, "parameters"), false);
  result.settings.arguments.push("new");
  assert.equal(args.length, 6);
});

test("Python script settings require a .py file, version and string argv without NUL", () => {
  for (const path of ["", "script.py.exe", "script.ps1", "script"]) assert.throws(() => forms.action(python({ script_path: path })), /скрипта/);
  assert.throws(() => forms.action(python({ version: "" })), /версию Python/);
  for (const arguments_ of [[3], ["bad\u0000value"], "a b"]) assert.throws(() => forms.action(python({ arguments: arguments_ })), /Аргументы/);
  assert.equal(forms.action(python({ script_path: "Task.PY" })).settings.script_path, "Task.PY");
  assert.deepEqual(forms.action(python({ env: '{"MULTI":"one\\ntwo"}', env_mode: "json" })).settings.env, { MULTI: "one\ntwo" });
});

test("Python interpreter settings retain venv paths, host argv and distinct environment", () => {
  const value = forms.pythonPlugin({ enabled: true, versions: [{ id: "project", name: "Project venv", executable: "C:/Project/.venv/Scripts/python.exe", output_encoding: "cp1251" }], arguments: "-u\n-B", cwd: " scripts ", env: "APP_ENV=test\nPYTHONPATH=custom" });
  assert.deepEqual(value, { enabled: true, settings: { versions: [{ id: "project", name: "Project venv", executable: "C:/Project/.venv/Scripts/python.exe", output_encoding: "cp1251" }], arguments: ["-u", "-B"], cwd: "scripts", env: { APP_ENV: "test", PYTHONPATH: "custom" } } });
  assert.deepEqual(forms.pythonPlugin({ enabled: false, versions: [], arguments: "", cwd: "" }).settings.env, {});
  assert.throws(() => forms.pythonPlugin({ enabled: false, versions: [{ id: "x", name: "Python", executable: "python.exe" }], arguments: "", cwd: "" }), /абсолютный путь/);
});

function interpretersSeed() {
  const seed = uiSeed();
  seed.plugin_catalog[0].category = "interpreter";
  seed.plugin_catalog.push({ id: "python", name: "Python", category: "interpreter", action_name: "Скрипт Python", can_discover: true, description: "Запуск Python-скриптов в выбранном окружении." });
  seed.plugin_catalog.push({ id: "notification", name: "Notifications", category: "action", action_name: "Уведомление", description: "Отправка уведомлений." });
  seed.plugins.python = { enabled: false, settings: { versions: [{ id: "project", name: "Project venv", executable: "C:/Project/.venv/Scripts/python.exe", output_encoding: "utf-8" }], arguments: ["-u"], cwd: "python-work", env: { SHARED: "global" } } };
  seed.plugins.notification = { enabled: false, settings: { destination: "local" } };
  return seed;
}
const providerCard = (ui, name) => {
  const card = ui.all(ui.get("#page")).find(node => node.attributes["aria-label"] === name);
  assert.ok(card, "provider card exists: " + name);
  return card;
};

test("interpreters navigation groups Python and PowerShell while plugins retain other extensions", async () => {
  const seed = interpretersSeed();
  const ui = await adminUI(seed);
  await ui.nav.find(node => node.dataset.view === "interpreters").fire("click");
  assert.equal(ui.get("#current-section").textContent, "Интерпретаторы");
  providerCard(ui, "Python"); providerCard(ui, "PowerShell");
  assert.doesNotMatch(ui.get("#page").textContent, /Notifications/);
  await ui.nav.find(node => node.dataset.view === "plugins").fire("click");
  assert.equal(ui.get("#current-section").textContent, "Плагины");
  const card = providerCard(ui, "Notifications");
  assert.doesNotMatch(ui.get("#page").textContent, /Project venv|Версий и окружений/);
  await ui.findButton(card, "Настроить").fire("click");
  ui.field(ui.get("#editor-body"), "Настройки плагина (JSON)").value = '{"destination":"other"}';
  await ui.get("#editor-form").fire("submit");
  assert.deepEqual(ui.writes[0].plugins.notification.settings, { destination: "other" });
  assert.deepEqual(ui.writes[0].plugins.powershell, seed.plugins.powershell);
  assert.deepEqual(ui.writes[0].plugins.python, seed.plugins.python);
});

test("Python discovery and shared settings editor preserve manual venv, PowerShell and action references", async () => {
  const seed = interpretersSeed();
  const ui = await adminUI(seed, async path => {
    assert.equal(path, "/admin/api/interpreters/python/discover");
    return discoveryReply([{ id: "python314", name: "Python 3.14", executable: "C:/Python314/python.exe" }]);
  });
  await ui.nav.find(node => node.dataset.view === "interpreters").fire("click");
  await ui.findButton(providerCard(ui, "Python"), "Настроить").fire("click");
  await flushUI();
  const body = ui.get("#editor-body");
  assert.equal(ui.discoveries.length, 1);
  assert.equal(ui.writes.length, 0);
  assert.equal(versionCards(ui).length, 2);
  assert.equal(ui.field(versionCards(ui)[0], "Путь к исполняемому файлу").value, "C:/Project/.venv/Scripts/python.exe");
  assert.equal(ui.field(body, "Общие аргументы Python").value, "-u");
  ui.field(body, "Интерпретатор включён").checked = true;
  ui.field(body, "Общие аргументы Python").value = "-u\n-B";
  ui.field(body, "Переменные окружения").value = "SHARED=changed\nLANGUAGE=python";
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].plugins.python.enabled, true);
  assert.deepEqual(ui.writes[0].plugins.python.settings.arguments, ["-u", "-B"]);
  assert.deepEqual(ui.writes[0].plugins.python.settings.env, { SHARED: "changed", LANGUAGE: "python" });
  assert.equal(ui.writes[0].plugins.python.settings.versions[0].id, "project");
  assert.deepEqual(ui.writes[0].plugins.powershell, seed.plugins.powershell);
  assert.deepEqual(ui.writes[0].webhook, seed.webhook);
});

test("Python action editor uses literal argv fields and per-action settings while interpreter is disabled", async () => {
  const seed = interpretersSeed();
  seed.webhook.python = { actions: [{ type: "plugin", plugin: "python", settings: { version: "project", script_path: "scripts/task.py", arguments: [], env: { MULTI: "one\ntwo" } } }] };
  const ui = await adminUI(seed);
  const hookRow = ui.all(ui.get("#page")).find(node => node.tag === "tr" && node.textContent.includes("Скрипт Python"));
  await ui.findButton(hookRow, "Изменить").fire("click");
  const body = ui.get("#editor-body");
  assert.match(body.textContent, /Интерпретатор выключен/);
  assert.equal(ui.field(body, "Версия Python / окружение").value, "project");
  assert.equal(ui.field(body, "Формат переменных окружения").value, "json");
  const args = ["one two", "", '$(whoami) "quoted"', "--mode", "test"];
  for (const argument of args) {
    await ui.findButton(body, "+ Добавить аргумент").fire("click");
    const inputs = ui.all(body).filter(node => node.attributes["aria-label"] === "Аргумент скрипта Python");
    inputs.at(-1).value = argument;
  }
  ui.field(body, "Рабочая папка").value = "override-work";
  ui.field(body, "Передавать JSON события в stdin").checked = true;
  await ui.get("#editor-form").fire("submit");
  const saved = ui.writes[0].webhook.python.actions[0];
  assert.deepEqual(saved.settings.arguments, args);
  assert.deepEqual(saved.settings.env, { MULTI: "one\ntwo" });
  assert.equal(saved.settings.cwd, "override-work");
  assert.equal(saved.settings.stdin_from_payload, true);
  assert.equal(saved.enabled, true);
  assert.equal(ui.writes[0].plugins.python.enabled, false);
  assert.deepEqual(ui.writes[0].webhook.deploy, seed.webhook.deploy);
});

test("Python detection failure still allows manual venv setup with Python defaults", async () => {
  const seed = interpretersSeed();
  delete seed.plugins.python;
  const ui = await adminUI(seed, async () => { throw new Error("offline"); });
  await ui.nav.find(node => node.dataset.view === "interpreters").fire("click");
  await ui.findButton(providerCard(ui, "Python"), "Включить").fire("click");
  await flushUI();
  const body = ui.get("#editor-body");
  assert.match(body.textContent, /добавить версию вручную/);
  assert.equal(ui.field(body, "Интерпретатор включён").checked, true);
  assert.equal(ui.field(body, "Общие аргументы Python").value, "-u");
  await ui.findButton(body, "+ Добавить версию").fire("click");
  const card = versionCards(ui)[0];
  ui.field(card, "Идентификатор").value = "custom";
  ui.field(card, "Название в списке").value = "Custom venv";
  ui.field(card, "Путь к исполняемому файлу").value = "/srv/project/.venv/bin/python";
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].plugins.python.settings.versions[0].executable, "/srv/project/.venv/bin/python");
  assert.deepEqual(ui.writes[0].plugins.python.settings.env, {});
  assert.deepEqual(ui.writes[0].plugins.powershell, seed.plugins.powershell);
});

function vcenter(overrides = {}) {
  return { id: "prod", name: "Production", url: "https://vc.example", username: "automation@vsphere.local", password: "new secret", ca_file: "", ...overrides };
}
function vsphere(overrides = {}) {
  return { type: "plugin", plugin: "vsphere", enabled: true, timeout_seconds: "30", max_output_bytes: "65536", vcenter: "prod", operation: "power_on", vm_name_source: "manual", vm_name: "app server α", vm_name_pointer: "/vm/name", ...overrides };
}
test("vSphere settings retain multiple vCenters, verified TLS and new credentials", () => {
  const result = forms.vspherePlugin({ enabled: true, vcenters: [vcenter(), vcenter({ id: "lab", name: "Lab", url: "https://vc-lab.example:8443/", ca_file: "certs/lab.pem", password: "  literal password  " })] });
  assert.equal(result.enabled, true);
  assert.equal(result.settings.vcenters.length, 2);
  assert.equal(result.settings.vcenters[1].url, "https://vc-lab.example:8443");
  assert.equal(result.settings.vcenters[1].password, "  literal password  ");
  assert.equal(result.settings.vcenters[1].ca_file, "certs/lab.pem");
  assert.equal(result.settings.vcenters[0].verify_tls, true);
  assert.equal(result.settings.vcenters[0].ca_file, null);
});
test("saved vCenter password stays omitted and identity changes require re-entry", () => {
  const saved = vcenter({ password: "", password_set: true, original_id: "prod", original_url: "https://vc.example/", original_username: "automation@vsphere.local" });
  const result = forms.vspherePlugin({ enabled: false, vcenters: [saved] });
  assert.equal(Object.hasOwn(result.settings.vcenters[0], "password"), false);
  assert.equal(Object.hasOwn(result.settings.vcenters[0], "password_set"), false);
  for (const change of [{ url: "https://other.example" }, { username: "other" }, { id: "other" }]) {
    assert.throws(() => forms.vspherePlugin({ vcenters: [{ ...saved, ...change }] }), /пароль заново/);
    assert.doesNotThrow(() => forms.vspherePlugin({ vcenters: [{ ...saved, ...change, password: "replacement" }] }));
  }
});
test("vCenter settings reject duplicate IDs, missing credentials and non-origin HTTPS URLs", () => {
  for (const row of [vcenter({ id: "bad id" }), vcenter({ name: "" }), vcenter({ username: "" }), vcenter({ password: "" }), vcenter({ password: "bad\0secret" })]) assert.throws(() => forms.vspherePlugin({ vcenters: [row] }));
  assert.throws(() => forms.vspherePlugin({ vcenters: [vcenter(), vcenter({ id: "PROD" })] }), /уникальный/);
  for (const url of ["http://vc.example", "https://user:secret@vc.example", "https://vc.example/api", "https://vc.example?token=secret", "https://vc.example#fragment", "https://vc.example:0", "not a URL"]) assert.throws(() => forms.vspherePlugin({ vcenters: [vcenter({ url })] }));
});
test("vSphere action serializes fixed vCenter and power operation with manual or payload VM name", () => {
  assert.deepEqual(forms.action(vsphere()).settings, { vcenter: "prod", operation: "power_on", vm_name_source: "manual", vm_name: "app server α", vm_name_pointer: null });
  const result = forms.action(vsphere({ operation: "power_off", vm_name_source: "payload", vm_name_pointer: "/vms/0/a~1b~0c", enabled: false }));
  assert.deepEqual(result.settings, { vcenter: "prod", operation: "power_off", vm_name_source: "payload", vm_name: null, vm_name_pointer: "/vms/0/a~1b~0c" });
  assert.equal(result.enabled, false);
});
test("vSphere actions reject malformed selectors and VM names before a save", () => {
  for (const change of [{ vcenter: "" }, { operation: "shutdown" }, { vm_name_source: "template" }, { vm_name: " " }, { vm_name: "line\nname" }, { vm_name: "x".repeat(1025) }, { vm_name_source: "payload", vm_name_pointer: "vm.name" }, { vm_name_source: "payload", vm_name_pointer: "/bad~2escape" }]) assert.throws(() => forms.action(vsphere(change)));
  assert.equal(forms.action(vsphere({ vm_name: "  exact name  " })).settings.vm_name, "  exact name  ");
});
function vsphereSeed() {
  const seed = interpretersSeed();
  seed.plugins.vsphere = { enabled: false, settings: { vcenters: [{ id: "prod", name: "Production", url: "https://vc.example", username: "automation@vsphere.local", verify_tls: true, ca_file: null, password_set: true }] } };
  seed.plugin_catalog.push({ id: "vsphere", name: "vSphere 8", category: "action", action_name: "Питание виртуальной машины", description: "Управление питанием ВМ в vSphere 8" });
  seed.webhook.vm = { actions: [{ type: "plugin", plugin: "vsphere", settings: forms.action(vsphere()).settings }] };
  return seed;
}
function vcenterCards(ui) { return ui.all(ui.get("#editor-body")).filter(node => node.className.split(" ").includes("vcenter-card")); }
test("vSphere plugin editor masks saved credentials and saves several vCenters without changing actions", async () => {
  const seed = vsphereSeed();
  const ui = await adminUI(seed);
  await ui.nav.find(node => node.dataset.view === "plugins").fire("click");
  assert.match(ui.get("#page").textContent, /vSphere 8/);
  await ui.findButton(providerCard(ui, "vSphere 8"), "Настроить").fire("click");
  const body = ui.get("#editor-body");
  const existing = vcenterCards(ui)[0];
  assert.equal(ui.field(existing, "Пароль vCenter").value, "");
  assert.equal(ui.field(existing, "Пароль vCenter").attributes.type, "password");
  assert.match(existing.textContent, /Пароль сохранён/);
  assert.equal(ui.field(existing, "Идентификатор vCenter").readOnly, true);
  await ui.findButton(body, "+ Добавить vCenter").fire("click");
  const added = vcenterCards(ui)[1];
  ui.field(added, "Идентификатор vCenter").value = "lab";
  ui.field(added, "Название vCenter").value = "Lab";
  ui.field(added, "Адрес vCenter").value = "https://vc-lab.example";
  ui.field(added, "Логин vCenter").value = "operator";
  const enteredPassword = ui.field(added, "Пароль vCenter");
  enteredPassword.value = "private-new-password";
  ui.field(added, "Файл доверенного CA").value = "certs/lab.pem";
  ui.field(body, "Плагин включён").checked = true;
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes.length, 1);
  const centers = ui.writes[0].plugins.vsphere.settings.vcenters;
  assert.equal(Object.hasOwn(centers[0], "password"), false);
  assert.equal(Object.hasOwn(centers[0], "password_set"), false);
  assert.equal(centers[1].password, "private-new-password");
  assert.equal(centers[1].verify_tls, true);
  assert.equal(enteredPassword.value, "");
  assert.deepEqual(ui.writes[0].webhook, seed.webhook);
  assert.deepEqual(ui.writes[0].plugins.powershell, seed.plugins.powershell);
});
test("vCenter editor requires a fresh password when a saved connection changes identity", async () => {
  const ui = await adminUI(vsphereSeed());
  await ui.nav.find(node => node.dataset.view === "plugins").fire("click");
  await ui.findButton(providerCard(ui, "vSphere 8"), "Настроить").fire("click");
  const center = vcenterCards(ui)[0];
  ui.field(center, "Адрес vCenter").value = "https://replacement.example";
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes.length, 0);
  assert.match(ui.get("#editor-error").textContent, /пароль заново/);
  const password = ui.field(center, "Пароль vCenter");
  password.value = "reentered";
  await ui.get("#editor-cancel").fire("click");
  assert.equal(password.value, "");
});
test("vSphere VM action editor switches between manual and payload names with selected power operation", async () => {
  const seed = vsphereSeed();
  seed.webhook = { vm: seed.webhook.vm };
  const ui = await adminUI(seed);
  await ui.findButton(ui.get("#page"), "Изменить").fire("click");
  const body = ui.get("#editor-body");
  assert.equal(ui.field(body, "Тип действия").value, "plugin:vsphere");
  assert.equal(ui.field(body, "vCenter").value, "prod");
  assert.match(body.textContent, /без завершения гостевой ОС/);
  ui.field(body, "Действие с ВМ").value = "power_off";
  ui.field(body, "Источник имени ВМ").value = "payload";
  await ui.field(body, "Источник имени ВМ").fire("change");
  assert.equal(ui.field(body, "Имя виртуальной машины").required, false);
  assert.equal(ui.field(body, "Поле payload с именем ВМ").required, true);
  ui.field(body, "Поле payload с именем ВМ").value = "/data/vm_name";
  await ui.get("#editor-form").fire("submit");
  const action = ui.writes[0].webhook.vm.actions[0];
  assert.deepEqual(action.settings, { vcenter: "prod", operation: "power_off", vm_name_source: "payload", vm_name: null, vm_name_pointer: "/data/vm_name" });
  assert.equal(ui.writes[0].plugins.vsphere.enabled, false);
});
test("disabled vSphere actions preserve a removed vCenter reference while editing", async () => {
  const seed = vsphereSeed();
  seed.webhook = { vm: seed.webhook.vm };
  seed.webhook.vm.actions[0].settings.vcenter = "removed";
  const ui = await adminUI(seed);
  await ui.findButton(ui.get("#page"), "Изменить").fire("click");
  const body = ui.get("#editor-body");
  assert.equal(ui.field(body, "vCenter").value, "removed");
  assert.match(body.textContent, /подключение не настроено/);
  await ui.get("#editor-form").fire("submit");
  assert.equal(ui.writes[0].webhook.vm.actions[0].settings.vcenter, "removed");
});
test("sidebar menu uses hook, shield, terminal and puzzle vector icons with accessible labels", () => {
  const html = fs.readFileSync(require.resolve("../hookbox/static/index.html"), "utf8");
  for (const [view, icon, label] of [["hooks", "hook", "Вебхуки"], ["access", "shield", "Доступ"], ["interpreters", "terminal", "Интерпретаторы"], ["plugins", "puzzle", "Плагины"]]) {
    const button = html.match(new RegExp('<button[^>]*data-view="' + view + '"[^>]*>([\\s\\S]*?)<\\/button>'))?.[1];
    assert.ok(button, "menu button exists: " + view);
    assert.match(button, new RegExp('data-icon="' + icon + '"'));
    assert.match(button, /aria-hidden="true"/);
    assert.match(button, /focusable="false"/);
    assert.match(button, /stroke="currentColor"/);
    assert.ok(button.includes(label));
  }
});
