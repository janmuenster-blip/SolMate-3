// Whirlpool-Widget für die iPhone-App „Scriptable“ (Balboa ControlMySpa).
//
// Läuft eigenständig auf dem iPhone, ohne SolMate OS und ohne Mac. E-Mail und Passwort der ControlMySpa-App
// fragt das Skript beim ersten Start ab; sie liegen nur im Schlüsselbund und gehen nur an iot.controlmyspa.com.
// Die Schnittstelle ist inoffiziell (Vorlage: Python-Paket „controlmyspa“) und kann sich jederzeit ändern.
//
// Die Tasten im Widget schalten direkt, ohne die App zu öffnen (Scriptable ab 1.8, iOS ab 17). Auf älteren Geräten
// öffnen sie kurz Scriptable und schalten dort.
//
// Einrichten: siehe README, Abschnitt „Whirlpool-Widget“.

const API = "https://iot.controlmyspa.com";
const KEY = { email: "whirlpool.email", password: "whirlpool.password", token: "whirlpool.token", blocked: "whirlpool.blocked" };
const REFRESH_MINUTES = 5; // frühestens; iOS lädt je nach Akku und Nutzung auch seltener
const TEMP_STEP = 1; // Grad je Tipp auf − oder +
// Die Cloud meldet Änderungen erst mit Verzögerung; so lange zeigt das Widget den gesendeten Wert.
const PENDING_MS = 90 * 1000;
// Übliche Grenzen je Temperaturbereich, falls die Cloud die des Geräts nicht nennt.
const LIMITS = {
  HIGH: { c: [27, 40], f: [80, 104] },
  LOW: { c: [10, 37], f: [50, 99] },
};

// Meldungen der Balboa-Steuerung (Nummern wie am Bedienfeld, dort z. B. M016).
const FAULTS = {
  15: "Temperaturfühler weichen ab",
  16: "Wasserdurchfluss gering",
  17: "Kein Wasserdurchfluss",
  18: "Einstellungen zurückgesetzt",
  20: "Uhr ausgefallen",
  21: "Einstellungen zurückgesetzt",
  22: "Speicherfehler der Steuerung",
  26: "Fühler weichen ab, Service rufen",
  27: "Heizung trocken",
  28: "Heizung evtl. trocken",
  29: "Wasser zu heiß",
  30: "Heizung zu heiß",
  31: "Fühler A defekt",
  32: "Fühler B defekt",
  34: "Pumpe hängt evtl. fest",
  35: "Überhitzung",
  36: "FI-Test fehlgeschlagen",
};
const NO_FAULT = [0, 19, 37]; // 19 = Anlauf nach dem Einschalten, 37 = Standby

class NetworkError extends Error {}
class LoginError extends Error {}
class OfflineError extends Error {}

// --- Schlüsselbund und Zwischenspeicher -------------------------------------------------------------

const secret = (key) => (Keychain.contains(key) ? Keychain.get(key) : null);
const forget = (...keys) => keys.forEach((key) => Keychain.contains(key) && Keychain.remove(key));

const fm = FileManager.local();
const cacheFile = fm.joinPath(fm.cacheDirectory(), "whirlpool.json");

// Inhalt: zuletzt gelesener Zustand, dazu „pending“ (gesendet, von der Cloud noch nicht bestätigt) und „notice“.
function loadRaw() {
  try {
    return fm.fileExists(cacheFile) ? JSON.parse(fm.readString(cacheFile)) : null;
  } catch (e) {
    return null;
  }
}

const saveCache = (raw) => fm.writeString(cacheFile, JSON.stringify(raw));
const fresh = (entry) => !!entry && Date.now() - entry.time < PENDING_MS;

// Gelesener Zustand mit den noch nicht bestätigten Änderungen darüber.
function overlay(raw) {
  if (!raw) return null;
  const state = JSON.parse(JSON.stringify(raw));
  for (const [key, entry] of Object.entries(raw.pending || {})) {
    if (!fresh(entry)) continue;
    const [group, number] = key.split(":");
    if (number === undefined) {
      state[group] = entry.value;
    } else {
      const part = (state[group] || []).find((p) => p.number === Number(number));
      if (part) part.on = entry.value;
    }
  }
  return state;
}

const loadCache = () => overlay(loadRaw());

function remember(key, value) {
  const raw = loadRaw();
  if (!raw) return;
  raw.pending = { ...raw.pending, [key]: { value, time: Date.now() } };
  delete raw.notice;
  saveCache(raw);
}

function setNotice(text) {
  const raw = loadRaw();
  if (raw) saveCache({ ...raw, notice: { text, time: Date.now() } });
}

// --- ControlMySpa ------------------------------------------------------------------------------------

async function send(method, path, body, token) {
  const req = new Request(API + path);
  req.method = method;
  req.timeoutInterval = 10;
  req.headers = { Accept: "application/json" };
  if (token) req.headers = { ...req.headers, Authorization: "Bearer " + token };
  if (body) {
    req.headers = { ...req.headers, "Content-Type": "application/json" };
    req.body = JSON.stringify(body);
  }
  let text;
  try {
    text = await req.loadString();
  } catch (e) {
    throw new NetworkError("Keine Verbindung zu ControlMySpa");
  }
  let json = null;
  try {
    json = JSON.parse(text);
  } catch (e) {
    // Fehlerseiten sind oft kein JSON; der Status entscheidet.
  }
  return { status: req.response.statusCode, json };
}

async function login() {
  const email = secret(KEY.email);
  const password = secret(KEY.password);
  if (!email || !password) throw new LoginError("Noch nicht angemeldet");
  // Nach einer Ablehnung nicht alle paar Minuten weiter probieren, sonst sperrt Balboa womöglich das Konto.
  if (secret(KEY.blocked)) throw new LoginError("Anmeldung abgelehnt");
  const { status, json } = await send("POST", "/auth/login", { email, password });
  if ([400, 401, 403].includes(status)) {
    Keychain.set(KEY.blocked, "1");
    throw new LoginError("Anmeldung abgelehnt");
  }
  const token = json && json.data && json.data.accessToken;
  if (status >= 300 || !token) throw new Error(`Anmeldung fehlgeschlagen (${status})`);
  Keychain.set(KEY.token, token);
  return token;
}

async function call(method, path, body) {
  let result = await send(method, path, body, secret(KEY.token) || (await login()));
  if (result.status === 401) {
    forget(KEY.token);
    result = await send(method, path, body, await login());
  }
  if (result.status < 200 || result.status >= 300) throw new Error(`ControlMySpa meldet Fehler ${result.status}`);
  return result.json;
}

async function findSpa() {
  const spas = (await call("GET", "/spas/owned")).data.spas || [];
  const spa = spas.find((s) => s.isDefault) || spas[0];
  if (!spa) throw new Error("Kein Whirlpool in diesem Konto");
  return spa._id;
}

// Störung als { text } oder null; undefined, wenn die Cloud dazu nichts liefert. „totalAlerts“ zählt auch alte
// Meldungen und steht deshalb nur im Menü.
function readFault(d) {
  const current = d.currentFaultMessage;
  const code = Number((current && current.code) || d.errorCode || 0);
  if (code && !NO_FAULT.includes(code)) {
    const name = FAULTS[code] || (current && current.description);
    return { text: name ? `${name} (${code})` : `Störung ${code}` };
  }
  const part = (d.components || []).find((c) => c.alertState && !["NONE", "OK", "NORMAL"].includes(c.alertState));
  if (part) return { text: `Störung: ${part.name || part.componentType}` };
  return "currentFaultMessage" in d || d.errorCode != null || d.totalAlerts != null ? null : undefined;
}

// Temperaturgrenzen des Geräts (Fahrenheit) in der angezeigten Einheit, auf halbe Grad nach innen gerundet.
function readLimits(d) {
  const r = d.rangeLimits;
  const unitKey = d.isCelsius ? "c" : "f";
  const pair = (low, high, fallback) => {
    if (!(Number(low) > 0 && Number(high) > Number(low))) return fallback[unitKey];
    if (!d.isCelsius) return [Number(low), Number(high)];
    return [Math.ceil(((low - 32) / 1.8) * 2 - 0.01) / 2, Math.floor(((high - 32) / 1.8) * 2 + 0.01) / 2];
  };
  return {
    HIGH: pair(r && r.highRangeLow, r && r.highRangeHigh, LIMITS.HIGH),
    LOW: pair(r && r.lowRangeLow, r && r.lowRangeHigh, LIMITS.LOW),
  };
}

async function notifyFault(before, fault) {
  // Nur bei Änderung, und nicht für das, was beim allerersten Lesen schon da war.
  if (!before || !fault || (before.fault && before.fault.text === fault.text)) return;
  const n = new Notification();
  n.identifier = "whirlpool.fault";
  n.title = "Whirlpool: Störung";
  n.body = `${fault.text}. Details stehen am Bedienfeld oder in der App ControlMySpa.`;
  try {
    await n.schedule();
  } catch (e) {
    // Mitteilungen nicht erlaubt: Das Widget zeigt die Störung trotzdem.
  }
}

// Antwort der Cloud ohne persönliche Angaben, zum Weitergeben bei der Fehlersuche.
function anonymous(value) {
  if (Array.isArray(value)) return value.map(anonymous);
  if (!value || typeof value !== "object") return value;
  const hidden = /serial|id$|email|phone|address|owner|dealer|oem|ssid|password|token|key|url|alias/i;
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, hidden.test(k) && v != null ? "***" : anonymous(v)]));
}

const readDashboard = async (id) => (await call("GET", `/spas/${id}/dashboard`)).data;

async function readState() {
  const cached = loadRaw();
  const id = (cached && cached.id) || (await findSpa());
  const d = await readDashboard(id);
  if (!d.hasCurrentState || d.currentTemp == null || d.currentTemp === "") {
    throw new OfflineError("Whirlpool offline");
  }
  const parts = (type) =>
    (d.components || [])
      .filter((c) => c.componentType === type)
      .map((c, i) => ({
        number: c.port == null || c.port === "" ? i : Number(c.port),
        on: !!c.value && c.value !== "OFF",
      }));
  // Die Cloud liefert immer Fahrenheit, auch wenn der Whirlpool auf Celsius steht.
  const temp = (f) => (d.isCelsius ? Math.round(((Number(f) - 32) * 50) / 9) / 10 : Number(f));
  const raw = {
    pending: (cached && cached.pending) || {},
    notice: cached && fresh(cached.notice) ? cached.notice : undefined,
    id,
    time: Date.now(),
    celsius: !!d.isCelsius,
    current: temp(d.currentTemp),
    desired: temp(d.desiredTemp),
    range: d.tempRange === "LOW" ? "LOW" : "HIGH",
    ready: d.heaterMode !== "REST",
    online: d.isOnline !== false,
    // Dieses Bauteil meldet die Cloud nur, solange die Heizung läuft.
    heating: (d.components || []).some((c) => c.componentType === "HEATER" && c.value !== "OFF"),
    fault: readFault(d),
    alerts: Number(d.totalAlerts) || 0,
    circulation: parts("CIRCULATION_PUMP").map((p) => p.on),
    limits: readLimits(d),
    lights: parts("LIGHT"),
    jets: parts("PUMP"),
    blowers: parts("BLOWER"),
  };
  saveCache(raw);
  await notifyFault(cached, raw.fault);
  return overlay(raw);
}

const command = (state, path, body) => call("POST", path, { spaId: state.id, via: "MOBILE", ...body });

const GROUPS = {
  lights: { type: "light", name: "Licht", symbol: "lightbulb.fill" },
  jets: { type: "jet", name: "Düse", symbol: "wind" },
  blowers: { type: "blower", name: "Gebläse", symbol: "wind" },
};

async function setPart(state, group, number, on) {
  await command(state, "/spa-command/component-state", {
    componentType: GROUPS[group].type,
    deviceNumber: number,
    state: on ? "HIGH" : "OFF",
  });
  remember(`${group}:${number}`, on);
}

const limits = (state) => (state.limits || { HIGH: LIMITS.HIGH[state.celsius ? "c" : "f"], LOW: LIMITS.LOW[state.celsius ? "c" : "f"] })[state.range];

async function setTemp(state, value) {
  await command(state, "/spa-commands/temperature/value", {
    value: state.celsius ? Math.round((value * 1.8 + 32) * 10) / 10 : value,
  });
  remember("desired", value);
}

async function setMode(state, key, path, body, value) {
  await command(state, path, body);
  remember(key, value);
}

// Taste im Widget: „waermer“, „kaelter“ oder z. B. „lights:0:an“. Liefert null oder einen Hinweis fürs Widget.
async function runAction(id) {
  let state = loadCache();
  // Nicht auf einem alten Stand aufsetzen: Am Bedienfeld kann inzwischen etwas geändert worden sein.
  if (!state || !state.online || Date.now() - state.time > 5 * 60 * 1000) state = await readState();
  if (!state.online) return "Offline, nicht gesendet";
  if (id === "waermer" || id === "kaelter") {
    const [min, max] = limits(state);
    const target = Math.min(max, Math.max(min, state.desired + (id === "waermer" ? TEMP_STEP : -TEMP_STEP)));
    if (target === state.desired) return id === "waermer" ? `Maximum ${max}°` : `Minimum ${min}°`;
    await setTemp(state, target);
    return null;
  }
  const match = /^(lights|jets|blowers):(\d+):(an|aus)$/.exec(id);
  if (!match || !state[match[1]].some((p) => p.number === Number(match[2]))) return "Unbekannte Taste";
  await setPart(state, match[1], Number(match[2]), match[3] === "an");
  return null;
}

// --- Anzeige -----------------------------------------------------------------------------------------

const unit = (state) => (state.celsius ? "°C" : "°F");
const num = (value) => String(value).replace(".", ",");
const clock = (time) => {
  const d = new Date(time);
  const two = (n) => String(n).padStart(2, "0");
  const old = Date.now() - time > 12 * 3600 * 1000;
  return (old ? `${two(d.getDate())}.${two(d.getMonth() + 1)}. ` : "") + `${two(d.getHours())}:${two(d.getMinutes())}`;
};

function text(stack, value, font, opacity = 1) {
  const t = stack.addText(value);
  t.font = font;
  t.textColor = Color.white();
  t.textOpacity = opacity;
  t.lineLimit = 1;
  t.minimumScaleFactor = 0.6;
  return t;
}

function icon(stack, name, size, color) {
  const image = stack.addImage(SFSymbol.named(name).image);
  image.imageSize = new Size(size, size);
  image.tintColor = color;
}

// Echte Tasten gibt es ab iOS 17 mit Scriptable 1.8, sonst öffnet ein Link kurz die App.
const interactive = (stack) => typeof stack.setAction === "function" && parseInt(Device.systemVersion(), 10) >= 17;

function button(row, width, height, label, on, id, fill) {
  const box = row.addStack();
  box.layoutVertically();
  box.size = new Size(width, height);
  box.cornerRadius = 10;
  box.backgroundColor = new Color("#ffffff", on ? 0.4 : 0.15);
  if (interactive(box)) box.setAction(label, { id });
  else box.url = `${URLScheme.forRunningScript()}?aktion=${encodeURIComponent(id)}`;
  const line = (add) => {
    const s = box.addStack();
    s.addSpacer();
    add(s);
    s.addSpacer();
  };
  box.addSpacer();
  fill(line);
  box.addSpacer();
}

const signButton = (row, width, height, sign, label, id) =>
  button(row, width, height, label, false, id, (line) => line((s) => text(s, sign, Font.boldSystemFont(20))));

function partButton(row, width, height, group, part, label) {
  const color = part.on ? new Color("#ffe27a") : Color.white();
  button(row, width, height, `${label} ${part.on ? "aus" : "ein"}`, part.on, `${group}:${part.number}:${part.on ? "aus" : "an"}`, (line) => {
    line((s) => icon(s, GROUPS[group].symbol, 16, color));
    if (width >= 40) line((s) => text(s, label, Font.mediumSystemFont(10)));
  });
}

// Alle schaltbaren Teile als [Gruppe, Teil, Beschriftung].
const allParts = (state) =>
  Object.keys(GROUPS).flatMap((group) =>
    state[group].map((part, i) => [group, part, GROUPS[group].name + (state[group].length > 1 ? ` ${i + 1}` : "")]),
  );

const heatText = (state) => (state.heating ? "Heizt" : "Heizt nicht");

function lockWidget(w, family, state, problem) {
  if (family === "accessoryInline") {
    w.addText(state ? `Whirlpool ${num(state.current)}${unit(state)}${problem ? " ?" : state.fault ? " ⚠" : state.heating ? " heizt" : ""}` : "Whirlpool –");
    return;
  }
  if (family === "accessoryCircular") {
    w.addAccessoryWidgetBackground = true;
    const t = w.addText(state ? `${num(state.current)}°` : "–");
    t.font = Font.boldSystemFont(17);
    t.minimumScaleFactor = 0.6;
    t.centerAlignText();
    return;
  }
  w.addText("Whirlpool").font = Font.semiboldSystemFont(13);
  w.addText(state ? `${num(state.current)}${unit(state)} → ${num(state.desired)}°` : "Keine Daten").font = Font.boldSystemFont(17);
  w.addText(problem || (state && state.fault ? `⚠ ${state.fault.text}` : state ? `${heatText(state)} · ${clock(state.time)}` : "")).font = Font.systemFont(11);
}

function buildWidget(state, problem, family) {
  const w = new ListWidget();
  w.url = URLScheme.forRunningScript();
  w.refreshAfterDate = new Date(Date.now() + REFRESH_MINUTES * 60 * 1000);
  if (family.startsWith("accessory")) {
    lockWidget(w, family, state, problem);
    return w;
  }

  const bg = new LinearGradient();
  const notice = state && fresh(state.notice) ? state.notice.text : null;
  const fault = !problem && state ? state.fault : null;
  let colors = ["#1295b8", "#0b4a78"];
  if (problem) colors = ["#4b5a66", "#2c363e"];
  else if (fault) colors = ["#c0392b", "#6d1b14"];
  bg.colors = colors.map((c) => new Color(c));
  bg.locations = [0, 1];
  w.backgroundGradient = bg;

  const small = family === "small";
  w.setPadding(12, 14, 12, 14);
  const alarm = notice || problem || (fault && fault.text);
  const head = w.addStack();
  head.centerAlignContent();
  icon(head, fault ? "exclamationmark.triangle.fill" : "drop.fill", 13, Color.white());
  head.addSpacer(5);
  // Hinweise brauchen im kleinen Widget den Platz der Überschrift.
  text(head, small && alarm ? alarm : "Whirlpool", Font.semiboldSystemFont(13));
  head.addSpacer();
  if (!small && alarm) {
    text(head, alarm, Font.semiboldSystemFont(12));
    head.addSpacer(6);
  }
  if (state && !(small && alarm)) text(head, clock(state.time), Font.systemFont(10), 0.8);
  w.addSpacer();

  if (!state) {
    text(w, problem || "Keine Daten", Font.semiboldSystemFont(15));
    text(w, "Antippen zum Öffnen", Font.systemFont(11), 0.8);
    return w;
  }

  // Ein alter Stand sagt nichts darüber, ob gerade geheizt wird.
  const heating = !problem && state.heating;
  const flame = (stack, size) => {
    icon(stack, "flame.fill", size, new Color("#ffb347"));
    stack.addSpacer(3);
  };
  const row = w.addStack();
  row.centerAlignContent();
  if (small) {
    const temps = row.addStack();
    temps.layoutVertically();
    text(temps, `${num(state.current)}${unit(state)}`, Font.boldRoundedSystemFont(30));
    const line = temps.addStack();
    line.centerAlignContent();
    if (heating) flame(line, 12);
    text(line, `Ziel ${num(state.desired)}°${heating ? " · heizt" : ""}`, Font.mediumSystemFont(12), 0.9);
    // Links in Flächen kennt iOS im kleinen Widget nicht; ohne echte Tasten bleibt es bei der Anzeige.
    if (interactive(row)) {
      w.addSpacer();
      const buttons = w.addStack();
      signButton(buttons, 38, 34, "−", "Kälter", "kaelter");
      buttons.addSpacer(5);
      signButton(buttons, 38, 34, "+", "Wärmer", "waermer");
      if (state.lights.length) {
        buttons.addSpacer(5);
        partButton(buttons, 38, 34, "lights", state.lights[0], "Licht");
      }
    }
    return w;
  }

  const temps = row.addStack();
  temps.layoutVertically();
  text(temps, `${num(state.current)}${unit(state)}`, Font.boldRoundedSystemFont(30));
  if (!problem) {
    const line = temps.addStack();
    line.centerAlignContent();
    if (heating) flame(line, 11);
    text(line, heatText(state), Font.mediumSystemFont(11), heating ? 1 : 0.8);
  }
  row.addSpacer();
  signButton(row, 44, 44, "−", "Kälter", "kaelter");
  row.addSpacer(6);
  const target = row.addStack();
  target.layoutVertically();
  target.size = new Size(60, 44);
  target.url = `${URLScheme.forRunningScript()}?aktion=temperatur`;
  const centered = (value, font, opacity) => {
    const s = target.addStack();
    s.addSpacer();
    text(s, value, font, opacity);
    s.addSpacer();
  };
  target.addSpacer();
  centered("Ziel", Font.systemFont(10), 0.8);
  centered(`${num(state.desired)}°`, Font.boldRoundedSystemFont(20));
  target.addSpacer();
  row.addSpacer(6);
  signButton(row, 44, 44, "+", "Wärmer", "waermer");

  const parts = allParts(state).slice(0, 5);
  if (parts.length) {
    w.addSpacer();
    const buttons = w.addStack();
    const width = Math.min(90, Math.floor((262 - 6 * (parts.length - 1)) / parts.length));
    buttons.addSpacer();
    parts.forEach(([group, part, label], i) => {
      if (i) buttons.addSpacer(6);
      partButton(buttons, width, 42, group, part, label);
    });
    buttons.addSpacer();
  }
  return w;
}

// --- Bedienung in der App ----------------------------------------------------------------------------

async function message(title, body) {
  const a = new Alert();
  a.title = title;
  a.message = body;
  a.addAction("OK");
  await a.presentAlert();
}

// Auswahl aus [Beschriftung, Funktion]; liefert die Funktion oder null bei Abbruch.
async function choose(title, body, entries, cancel) {
  const a = new Alert();
  a.title = title;
  a.message = body;
  entries.forEach(([label]) => a.addAction(label));
  a.addCancelAction(cancel);
  const index = await a.presentSheet();
  return index < 0 ? null : entries[index][1];
}

async function askLogin(reason) {
  const a = new Alert();
  a.title = "ControlMySpa-Anmeldung";
  a.message = (reason ? reason + ".\n" : "") + "Dieselben Daten wie in der App ControlMySpa. Sie bleiben im Schlüsselbund dieses iPhones.";
  a.addTextField("E-Mail", secret(KEY.email) || "").setEmailAddressKeyboard();
  a.addSecureTextField("Passwort", "");
  a.addAction("Anmelden");
  a.addCancelAction("Abbrechen");
  if ((await a.presentAlert()) < 0) return false;
  const email = a.textFieldValue(0).trim();
  const password = a.textFieldValue(1);
  forget(KEY.token, KEY.blocked);
  if (fm.fileExists(cacheFile)) fm.remove(cacheFile); // evtl. anderes Konto
  if (email) Keychain.set(KEY.email, email);
  if (password) Keychain.set(KEY.password, password);
  return true;
}

function logout() {
  forget(...Object.values(KEY));
  if (fm.fileExists(cacheFile)) fm.remove(cacheFile);
}

async function askTemp(state) {
  const [min, max] = limits(state);
  const a = new Alert();
  a.title = "Zieltemperatur";
  a.message = `Im Bereich „${state.range === "HIGH" ? "Hoch" : "Niedrig"}“: ${min} bis ${max} ${unit(state)}`;
  a.addTextField(String(max), num(state.desired)).setDecimalPadKeyboard();
  a.addAction("Einstellen");
  a.addCancelAction("Abbrechen");
  if ((await a.presentAlert()) < 0) return;
  const input = a.textFieldValue(0).trim().replace(",", ".");
  const value = Math.round(Number(input) * 2) / 2;
  if (!input || !(value >= min && value <= max)) {
    await message("Nicht eingestellt", `Bitte einen Wert von ${min} bis ${max} ${unit(state)} eingeben.`);
    return;
  }
  await setTemp(state, value);
}

const partEntries = (state) =>
  allParts(state).map(([group, part, label]) => [
    `${label} ${part.on ? "ausschalten" : "einschalten"}`,
    () => setPart(state, group, part.number, !part.on),
  ]);

function moreEntries(state) {
  return [
    [
      state.ready ? "Heizmodus: Ruhe (heizt nur beim Filtern)" : "Heizmodus: Bereit (hält die Temperatur)",
      () => setMode(state, "ready", "/spa-commands/temperature/heater-mode", { mode: state.ready ? "REST" : "READY" }, !state.ready),
    ],
    [
      state.range === "HIGH" ? "Temperaturbereich: Niedrig" : "Temperaturbereich: Hoch",
      () => {
        const range = state.range === "HIGH" ? "LOW" : "HIGH";
        return setMode(state, "range", "/spa-commands/temperature/range", { range }, range);
      },
    ],
    [
      "Diagnose kopieren",
      async () => {
        Pasteboard.copyString(JSON.stringify(anonymous(await readDashboard(state.id)), null, 1));
        await message("Kopiert", "Die Antwort der Cloud liegt ohne Seriennummer und Kontodaten in der Zwischenablage.");
      },
    ],
    [
      "Abmelden",
      async () => {
        logout();
        return "logout";
      },
    ],
  ];
}

function describe(state) {
  const parts = [
    `Wasser ${num(state.current)}${unit(state)}, Ziel ${num(state.desired)}${unit(state)}`,
    heatText(state) + (state.circulation && state.circulation.length ? `, Umwälzpumpe ${state.circulation.some((on) => on) ? "läuft" : "aus"}` : ""),
    `Störungen: ${state.fault ? state.fault.text : state.fault === null ? "keine gemeldet" : "keine Angabe von Balboa"}${state.alerts ? `, ${state.alerts} im Protokoll` : ""}`,
    `Heizmodus ${state.ready ? "Bereit" : "Ruhe"}, Bereich ${state.range === "HIGH" ? "Hoch" : "Niedrig"}`,
  ];
  if (!state.online) parts.push("Achtung: Der Whirlpool ist gerade offline.");
  return parts.join("\n");
}

async function submenu(title, entries) {
  const action = await choose(title, "", entries, "Zurück");
  return action ? action() : false;
}

async function menu(start) {
  let next = start;
  for (;;) {
    let state;
    try {
      state = await readState();
      if (next === "temperatur") {
        next = null;
        await askTemp(state);
        return;
      }
      if (next) {
        const notice = await runAction(next);
        next = null;
        await message("Whirlpool", notice || "Gesendet.");
        return;
      }
      const entries = [["Zieltemperatur einstellen", () => askTemp(state)], ...partEntries(state)];
      entries.push(["Weitere Einstellungen", () => submenu("Weitere Einstellungen", moreEntries(state))]);
      entries.push(["Aktualisieren", async () => {}]);
      const action = await choose("Whirlpool", describe(state), entries, "Schließen");
      if (!action || (await action()) === "logout") return;
    } catch (e) {
      if (e instanceof LoginError) {
        if (!(await askLogin(secret(KEY.email) ? e.message : ""))) return;
        continue;
      }
      const retry = await choose("Whirlpool", e.message, [["Erneut versuchen", true], ["Neu anmelden", "login"]], "Schließen");
      if (!retry) return;
      if (retry === "login" && !(await askLogin(""))) return;
    }
  }
}

// --- Start -------------------------------------------------------------------------------------------

if (config.runsInWidget) {
  let state = null;
  let problem = null;
  if (args.widgetAction) {
    // Danach lädt iOS das Widget noch einmal; Hinweis und gesendeter Wert liegen deshalb im Zwischenspeicher.
    try {
      const notice = await runAction(args.widgetAction.id);
      if (notice) setNotice(notice);
    } catch (e) {
      // Bei einer Zeitüberschreitung kann der Befehl trotzdem angekommen sein.
      setNotice(e instanceof NetworkError ? "Nicht bestätigt" : "Nicht gesendet");
    }
  }
  try {
    state = await readState();
    if (!state.online) problem = "Offline";
  } catch (e) {
    if (e instanceof LoginError) problem = secret(KEY.email) ? "Anmeldung prüfen" : "Bitte anmelden";
    else problem = e instanceof OfflineError ? "Offline" : "Keine Verbindung";
    state = loadCache();
  }
  Script.setWidget(buildWidget(state, problem, config.widgetFamily || "small"));
} else {
  await menu(args.queryParameters.aktion);
}
Script.complete();
