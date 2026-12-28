// Spielt tools/ios/Whirlpool.js mit nachgebauter Scriptable-Umgebung und Balboa-Cloud durch.
// Aufruf: node whirlpool_harness.js <Skript> – Szenario als JSON auf stdin, Ergebnis als JSON auf stdout.
const fs = require("fs");
const sc = JSON.parse(fs.readFileSync(0, "utf8"));
const out = { calls: [], texts: [], urls: [], actions: [], notifications: [], clipboard: null, refresh: null, alerts: [], widget: false };
const keys = { ...(sc.keychain || {}) };
const files = sc.cache ? { "/c/whirlpool.json": JSON.stringify(sc.cache) } : {};
const answers = [...(sc.answers || [])];

// Unbekannte Eigenschaften einer nachgebauten Klasse sind ein Tippfehler im Skript.
const strict = (o, name) =>
  new Proxy(o, {
    get(t, p) {
      if (p in t || typeof p === "symbol" || p === "then") return t[p];
      throw new Error(`${name}.${String(p)} gibt es nicht`);
    },
  });
const node = () => strict({ centerAlignText() {} }, "Element");
const stack = (name, extra = {}) => {
  const o = {
    addText(s) { if (typeof s !== "string") throw new Error("addText braucht Text"); out.texts.push(s); return node(); },
    addImage: () => node(), addStack: () => stack("Stack"), addSpacer() {}, layoutVertically() {}, centerAlignContent() {}, setPadding() {}, ...extra,
  };
  if (!sc.old && name === "Stack") o.setAction = (label, options) => out.actions.push([label, options.id]);
  return new Proxy(o, { set(t, p, v) { if (p === "url") out.urls.push(v); if (p === "refreshAfterDate") out.refresh = Math.round((v - Date.now()) / 60000); t[p] = v; return true; } });
};
class Alert {
  constructor() { this.actions = []; this.values = []; this.fields = []; }
  addAction(a) { this.actions.push(a); }
  addCancelAction() {}
  addTextField(_, v) { this.fields.push(v); return { setEmailAddressKeyboard() {}, setDecimalPadKeyboard() {} }; }
  addSecureTextField(_, v) { this.fields.push(v); return {}; }
  textFieldValue(i) { return this.values[i] ?? this.fields[i]; }
  async present() {
    out.alerts.push({ title: this.title, message: this.message, actions: this.actions });
    if (this.actions.length === 1 && this.actions[0] === "OK") return 0;
    const a = answers.shift();
    if (a == null) return -1;
    this.values = a.values || [];
    const i = this.actions.indexOf(a.tap);
    if (i < 0) throw new Error(`„${a.tap}“ fehlt in ${JSON.stringify(this.actions)}`);
    return i;
  }
  presentAlert() { return this.present(); }
  presentSheet() { return this.present(); }
}
class Request {
  constructor(url) { this.url = url; }
  async loadString() {
    if (sc.noNetwork) throw new Error("offline");
    const path = this.url.replace("https://iot.controlmyspa.com", "");
    const body = this.body ? JSON.parse(this.body) : null;
    const auth = (this.headers.Authorization || "").replace("Bearer ", "");
    out.calls.push([this.method, path, body]);
    const reply = (statusCode, data) => { this.response = { statusCode }; return JSON.stringify({ data }); };
    if (path === "/auth/login") return body.password === "richtig" ? reply(200, { accessToken: "neu" }) : reply(401, null);
    if (auth !== "neu") return reply(401, null);
    if (path === "/spas/owned") return reply(200, { spas: [{ _id: "a" }, { _id: "b", isDefault: true }] });
    if (path === "/spas/b/dashboard") return reply(200, sc.dashboard);
    if (this.method === "POST" && sc.timeoutCommands) throw new Error("timeout");
    if (this.method === "POST" && sc.failCommands) return reply(500, null);
    if (this.method === "POST") return reply(200, {});
    return reply(404, null);
  }
}
const fonts = new Proxy({}, { get: () => () => ({}) });
const env = {
  Alert, Request,
  Keychain: { contains: (k) => k in keys, get: (k) => keys[k], set: (k, v) => { keys[k] = v; }, remove: (k) => { delete keys[k]; } },
  FileManager: { local: () => ({ joinPath: (a, b) => `${a}/${b}`, cacheDirectory: () => "/c", fileExists: (f) => f in files, readString: (f) => files[f], writeString: (f, s) => { files[f] = s; }, remove: (f) => { delete files[f]; } }) },
  Color: Object.assign(class {}, { white: () => ({}) }), Font: fonts, Size: class {}, LinearGradient: class {},
  SFSymbol: { named: () => ({ image: {} }) },
  ListWidget: class { constructor() { return stack("ListWidget"); } },
  URLScheme: { forRunningScript: () => "scriptable:///run/Whirlpool" },
  Notification: class { async schedule() { out.notifications.push([this.title, this.body]); } },
  Pasteboard: { copyString: (t) => { out.clipboard = JSON.parse(t); } },
  Device: { systemVersion: () => (sc.old ? "16.7" : "26.1") },
  Script: { setWidget() { out.widget = true; }, complete() {} },
  config: { runsInWidget: !!sc.widget, widgetFamily: sc.widget },
  args: { queryParameters: sc.query || {}, widgetAction: sc.action ? { id: sc.action } : null },
};
const AsyncFunction = (async () => {}).constructor;
new AsyncFunction(...Object.keys(env), fs.readFileSync(process.argv[2], "utf8"))(...Object.values(env)).then(
  () => console.log(JSON.stringify({ ...out, keychain: keys, cache: files["/c/whirlpool.json"] ? JSON.parse(files["/c/whirlpool.json"]) : null })),
  (e) => { console.error(e); process.exit(1); },
);
