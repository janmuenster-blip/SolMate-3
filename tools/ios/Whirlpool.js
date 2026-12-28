// Whirlpool-Widget für die iPhone-App „Scriptable“ (Balboa ControlMySpa).
//
// Läuft eigenständig auf dem iPhone, ohne SolMate OS und ohne Mac. E-Mail und Passwort der ControlMySpa-App
// fragt das Skript beim ersten Start ab; sie liegen nur im Schlüsselbund und gehen nur an iot.controlmyspa.com.
// Die Schnittstelle ist inoffiziell (Vorlage: Python-Paket „controlmyspa“) und kann sich jederzeit ändern.
//
// Einrichten: siehe README, Abschnitt „Whirlpool-Widget“.

const API = "https://iot.controlmyspa.com";
const KEY = { email: "whirlpool.email", password: "whirlpool.password", token: "whirlpool.token", blocked: "whirlpool.blocked" };
const REFRESH_MINUTES = 15;
// Übliche Grenzen der Balboa-Steuerung je Temperaturbereich.
const LIMITS = {
  HIGH: { c: [27, 40], f: [80, 104] },
  LOW: { c: [10, 37], f: [50, 99] },
};

class LoginError extends Error {}
class OfflineError extends Error {}

// --- Schlüsselbund und Zwischenspeicher -------------------------------------------------------------

const secret = (key) => (Keychain.contains(key) ? Keychain.get(key) : null);
const forget = (...keys) => keys.forEach((key) => Keychain.contains(key) && Keychain.remove(key));

const fm = FileManager.local();
const cacheFile = fm.joinPath(fm.cacheDirectory(), "whirlpool.json");

function loadCache() {
  try {
    return fm.fileExists(cacheFile) ? JSON.parse(fm.readString(cacheFile)) : null;
  } catch (e) {
    return null;
  }
}

function saveCache(state) {
  fm.writeString(cacheFile, JSON.stringify(state));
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
  const text = await req.loadString();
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

async function readState() {
  const cached = loadCache();
  const id = (cached && cached.id) || (await findSpa());
  const d = (await call("GET", `/spas/${id}/dashboard`)).data;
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
  const state = {
    id,
    time: Date.now(),
    celsius: !!d.isCelsius,
    current: temp(d.currentTemp),
    desired: temp(d.desiredTemp),
    range: d.tempRange === "LOW" ? "LOW" : "HIGH",
    ready: d.heaterMode !== "REST",
    online: d.isOnline !== false,
    lights: parts("LIGHT"),
    jets: parts("PUMP"),
    blowers: parts("BLOWER"),
  };
  saveCache(state);
  return state;
}

const command = (state, path, body) => call("POST", path, { spaId: state.id, via: "MOBILE", ...body });

const setPart = (state, type, part) =>
  command(state, "/spa-command/component-state", {
    componentType: type,
    deviceNumber: part.number,
    state: part.on ? "OFF" : "HIGH",
  });

const setTemp = (state, value) =>
  command(state, "/spa-commands/temperature/value", {
    value: state.celsius ? Math.round((value * 1.8 + 32) * 10) / 10 : value,
  });

// --- Anzeige -----------------------------------------------------------------------------------------

const unit = (state) => (state.celsius ? "°C" : "°F");
const num = (value) => String(value).replace(".", ",");
const clock = (time) => {
  const d = new Date(time);
  const two = (n) => String(n).padStart(2, "0");
  const old = Date.now() - time > 12 * 3600 * 1000;
  return (old ? `${two(d.getDate())}.${two(d.getMonth() + 1)}. ` : "") + `${two(d.getHours())}:${two(d.getMinutes())}`;
};
const anyOn = (parts) => parts.some((p) => p.on);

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

function button(row, symbol, label, on, action) {
  const box = row.addStack();
  box.layoutVertically();
  box.centerAlignContent();
  box.size = new Size(62, 56);
  box.cornerRadius = 12;
  box.backgroundColor = new Color("#ffffff", on ? 0.35 : 0.14);
  box.url = `${URLScheme.forRunningScript()}?aktion=${action}`;
  const line = (fill) => {
    const s = box.addStack();
    s.addSpacer();
    fill(s);
    s.addSpacer();
  };
  line((s) => icon(s, symbol, 20, on ? new Color("#ffe27a") : Color.white()));
  box.addSpacer(4);
  line((s) => text(s, label, Font.mediumSystemFont(11)));
}

function lockWidget(w, family, state, problem) {
  if (family === "accessoryInline") {
    w.addText(state ? `Whirlpool ${num(state.current)}${unit(state)}${problem ? " ?" : ""}` : "Whirlpool –");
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
  w.addText(problem || (state ? `Stand ${clock(state.time)}` : "")).font = Font.systemFont(11);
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
  bg.colors = problem ? [new Color("#4b5a66"), new Color("#2c363e")] : [new Color("#1295b8"), new Color("#0b4a78")];
  bg.locations = [0, 1];
  w.backgroundGradient = bg;

  const head = w.addStack();
  head.centerAlignContent();
  icon(head, "drop.fill", 13, Color.white());
  head.addSpacer(5);
  text(head, "Whirlpool", Font.semiboldSystemFont(13));
  w.addSpacer();

  if (!state) {
    text(w, problem || "Keine Daten", Font.semiboldSystemFont(15));
    text(w, "Antippen zum Öffnen", Font.systemFont(11), 0.8);
    return w;
  }

  const row = w.addStack();
  row.centerAlignContent();
  const temps = row.addStack();
  temps.layoutVertically();
  text(temps, `${num(state.current)}${unit(state)}`, Font.boldRoundedSystemFont(32));
  text(temps, `Ziel ${num(state.desired)}${unit(state)}`, Font.mediumSystemFont(13), 0.9);
  if (family !== "small") {
    row.addSpacer();
    button(row, "thermometer", "Ziel", false, "temperatur");
    if (state.lights.length) {
      row.addSpacer(6);
      button(row, "lightbulb.fill", "Licht", anyOn(state.lights), "licht");
    }
    if (state.jets.length + state.blowers.length) {
      row.addSpacer(6);
      button(row, "wind", "Düsen", anyOn([...state.jets, ...state.blowers]), "duesen");
    }
  }
  w.addSpacer();
  text(w, `${problem ? problem + " · " : ""}Stand ${clock(state.time)}`, Font.systemFont(10), 0.75);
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
  const [min, max] = LIMITS[state.range][state.celsius ? "c" : "f"];
  const a = new Alert();
  a.title = "Zieltemperatur";
  a.message = `Im Bereich „${state.range === "HIGH" ? "Hoch" : "Niedrig"}“: ${min} bis ${max} ${unit(state)}`;
  a.addTextField(String(max), num(state.desired)).setDecimalPadKeyboard();
  a.addAction("Einstellen");
  a.addCancelAction("Abbrechen");
  if ((await a.presentAlert()) < 0) return false;
  const input = a.textFieldValue(0).trim().replace(",", ".");
  const value = Math.round(Number(input) * 2) / 2;
  if (!input || !(value >= min && value <= max)) {
    await message("Nicht eingestellt", `Bitte einen Wert von ${min} bis ${max} ${unit(state)} eingeben.`);
    return false;
  }
  await setTemp(state, value);
  return true;
}

function partEntries(state, type, parts, name) {
  return parts.map((p, i) => [
    `${name}${parts.length > 1 ? " " + (i + 1) : ""} ${p.on ? "ausschalten" : "einschalten"}`,
    async () => {
      await setPart(state, type, p);
      return true;
    },
  ]);
}

const lightEntries = (s) => partEntries(s, "light", s.lights, "Licht");
const jetEntries = (s) => [...partEntries(s, "jet", s.jets, "Düsen"), ...partEntries(s, "blower", s.blowers, "Gebläse")];

function moreEntries(state) {
  return [
    [
      state.ready ? "Heizmodus: Ruhe (heizt nur beim Filtern)" : "Heizmodus: Bereit (hält die Temperatur)",
      async () => {
        await command(state, "/spa-commands/temperature/heater-mode", { mode: state.ready ? "REST" : "READY" });
        return true;
      },
    ],
    [
      state.range === "HIGH" ? "Temperaturbereich: Niedrig" : "Temperaturbereich: Hoch",
      async () => {
        await command(state, "/spa-commands/temperature/range", { range: state.range === "HIGH" ? "LOW" : "HIGH" });
        return true;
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
    `Heizmodus ${state.ready ? "Bereit" : "Ruhe"}, Bereich ${state.range === "HIGH" ? "Hoch" : "Niedrig"}`,
  ];
  if (!state.online) parts.push("Achtung: Der Whirlpool ist gerade offline.");
  return parts.join("\n");
}

const wait = (ms) => new Promise((resolve) => Timer.schedule(ms, false, resolve));

// Eine Aktion ausführen, dann neu lesen. Die Cloud hinkt bis zu einer Minute hinterher.
async function perform(action) {
  const result = await action();
  if (result === true) {
    await wait(3000);
    await message("Gesendet", "Die Anzeige kann bis zu eine Minute hinterherhinken.");
  }
  return result;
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
      let action;
      if (next === "temperatur") action = () => askTemp(state);
      else if (next === "licht" && state.lights.length === 1) action = lightEntries(state)[0][1];
      else if (next === "licht" && state.lights.length) action = () => submenu("Licht", lightEntries(state));
      else if (next === "duesen" && jetEntries(state).length) action = () => submenu("Düsen", jetEntries(state));
      const direct = !!action;
      next = null;
      if (!direct) {
        const entries = [["Zieltemperatur einstellen", () => askTemp(state)], ...lightEntries(state), ...jetEntries(state)];
        entries.push(["Weitere Einstellungen", () => submenu("Weitere Einstellungen", moreEntries(state))]);
        entries.push(["Aktualisieren", async () => false]);
        action = await choose("Whirlpool", describe(state), entries, "Schließen");
        if (!action) return;
      }
      const result = await perform(action);
      if (direct || result === "logout") return;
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
