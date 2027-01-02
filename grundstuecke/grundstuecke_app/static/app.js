'use strict';
const $ = s => document.querySelector(s);
const el = (tag, attr = {}, ...kinder) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attr)) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kinder.flat().filter(k => k != null && k !== false));
  return e;
};
const euro = n => Math.round(n).toLocaleString('de-DE') + ' €';
const note1 = n => n.toLocaleString('de-DE', {maximumFractionDigits: 1});
const stufe = n => n == null ? 'offen' : n >= 7.5 ? 'gut' : n >= 5 ? 'pruefen' : 'kritisch';
const STUFE = {gut: 'Gut geeignet', pruefen: 'Genauer prüfen', kritisch: 'Kritisch', offen: 'Noch offen'};
const BORIS = 'https://www.gutachterausschuesse-bw.de/borisbw/?lang=de';
const ERFRAGBAR = ['bebaubarkeit', 'starkregen', 'altlasten', 'baulasten', 'grundbuch'];

async function api(pfad, opt = {}) {
  let r;
  try {
    r = await fetch('/api/' + pfad, opt.body ? {...opt, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(opt.body)} : opt);
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new Error('Keine Verbindung zur App auf dem Mac.');
  }
  if (!r.ok) {
    const t = await r.text();
    let m = t;
    try { m = JSON.parse(t).fehler || t; } catch (_) { /* reiner Text */ }
    throw new Error(r.status === 500 ? 'Unerwarteter Fehler in der App.' : m);
  }
  return r.json();
}

/* ---------- Karte ---------- */
const map = L.map('map', {zoomControl: false, maxZoom: 20, minZoom: 7});
L.control.zoom({position: 'topleft', zoomInTitle: 'Vergrößern', zoomOutTitle: 'Verkleinern'}).addTo(map);
const STUTTGART = [[48.692, 9.039], [48.867, 9.316]];   // Startansicht, danach gilt der zuletzt gesehene Ausschnitt
let start = null;
try { start = JSON.parse(localStorage.getItem('ausschnitt')); } catch (_) { /* Standard */ }
if (start) map.setView([start[0], start[1]], start[2]); else map.fitBounds(STUTTGART);
map.on('moveend', () => {
  const c = map.getCenter();
  try { localStorage.setItem('ausschnitt', JSON.stringify([c.lat, c.lng, map.getZoom()])); } catch (_) { /* privat */ }
});
const LGL = 'https://owsproxy.lgl-bw.de/owsproxy/ows/WMS_LGL-BW_', RO = 'https://www.geoportal-raumordnung-bw.de/ows/services/';
const wms = (url, layers, o = {}) => L.tileLayer.wms(url, {layers, format: 'image/png', transparent: true, version: '1.3.0', maxZoom: 20, ...o});
// LUBW (ArcGIS): Kartenbild je Kachel über die Export-Schnittstelle
const Arcgis = L.TileLayer.extend({
  getTileUrl(k) {
    const s = this.getTileSize(), a = k.scaleBy(s), z = k.z;
    const p = [map.options.crs.project(map.unproject(a, z)), map.options.crs.project(map.unproject(a.add(s), z))];
    return `${this.options.basis}${this.options.dienst}/MapServer/export?bbox=${p[0].x},${p[1].y},${p[1].x},${p[0].y}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image&layers=show:${this.options.ebenen}`;
  }
});
const lubw = (dienst, ebenen = '0', o = {}) => new Arcgis('', {basis: 'https://rips-gdi.lubw.baden-wuerttemberg.de/arcgis/rest/services/', dienst, ebenen, opacity: .6, maxZoom: 20, attribution: 'LUBW', ...o});
const uba = ebenen => new Arcgis('', {basis: 'https://datahub.uba.de/server/rest/services/', dienst: 'VeLa/LK', ebenen, opacity: .55, maxZoom: 20, attribution: 'Umweltbundesamt'});
const grund = {
  'Karte': L.tileLayer('https://sgx.geodatenzentrum.de/wmts_basemapde/tile/1.0.0/de_basemapde_web_raster_farbe/default/GLOBAL_WEBMERCATOR/{z}/{y}/{x}.png', {maxZoom: 20, maxNativeZoom: 18, attribution: '© basemap.de / BKG'}),
  'Luftbild': wms(LGL + 'ATKIS_DOP_20_C', 'IMAGES_DOP_20_RGB', {transparent: false, format: 'image/jpeg', attribution: 'LGL, www.lgl-bw.de'})
};
const ueber = {
  'Flurstücke': wms(LGL + 'ALKIS_Basis_transparent', 'nora:ALKIS_Basis_transparent', {minZoom: 16, attribution: 'LGL, www.lgl-bw.de, dl-de/by-2-0'}),
  'Hochwasser HQ100': lubw('wms/UIS_0100000026600003'),
  'Hochwasser extrem': lubw('wms/UIS_0100000026600004', '0', {opacity: .45}),
  'Straßenlärm': uba('4110,4210'),
  'Schienenlärm': uba('5110,5210'),
  'Fluglärm': uba('6110,6210'),
  'Baudenkmale': wms('https://owsproxy.lgl-bw.de/owsproxy/ows/WMS_LAD_Kulturdenkmale_Bau_Kunstdenkmalpflege', 'lad:bau_und_kunstdenkmalpflege_kulturdenkmale,lad:bau_und_kunstdenkmalpflege_gesamtanlagen', {opacity: .6, attribution: 'Landesamt für Denkmalpflege BW'}),
  'Flächennutzungsplan': wms(RO + 'org.1.893a6cec-c94d-46bc-8b73-f46e29232f43_wms', 'fnp0', {opacity: .55, attribution: 'Geoportal Raumordnung BW'}),
  'Bebauungspläne': wms(RO + 'org.1.89ce64b3-5e63-440c-ae65-cbbe2f7a08c0_wms', 'bplgelt', {opacity: .55, attribution: 'Geoportal Raumordnung BW'}),
  'Windkraft-Vorranggebiete': wms(RO + 'org.1.09570b44-6616-4482-8680-90743239483d_wms', 'pg_8174_windenergie', {opacity: .7, attribution: 'Geoportal Raumordnung BW'}),
  'Wasserschutzgebiete': lubw('wfs/Wasserschutzgebiet', '0', {opacity: .4})
};
grund.Karte.addTo(map); ueber['Flurstücke'].addTo(map);
L.control.layers(grund, ueber, {position: 'topright'}).addTo(map);
map.attributionControl.setPrefix(false);

const LEGENDE = {'Flächennutzungsplan': RO + 'org.1.893a6cec-c94d-46bc-8b73-f46e29232f43_wms?service=WMS&version=1.1.1&request=GetLegendGraphic&format=image/png&layer=fnp0'};
function legende() {
  const box = $('#legende');
  box.replaceChildren();
  for (const [name, ebene] of Object.entries(ueber)) {
    if (!map.hasLayer(ebene) || name === 'Flurstücke') continue;
    box.append(el('div', {}, name.endsWith('lärm') ? name + ' ab 55 dB(A)' : name));
    if (LEGENDE[name]) box.append(el('img', {src: LEGENDE[name], alt: 'Legende ' + name, style: 'max-width:100%;background:#fff'}));
  }
  box.hidden = !box.childNodes.length;
}
map.on('overlayadd overlayremove', legende);

const auswahl = L.geoJSON(null, {style: {color: '#b93d26', weight: 3, fillColor: '#b93d26', fillOpacity: .18}, interactive: false}).addTo(map);
const lueckenEbene = L.geoJSON(null, {
  style: {color: '#1f5f99', weight: 2, fillColor: '#2f7fc4', fillOpacity: .32},
  onEachFeature: (f, l) => {
    const p = f.properties;
    l.bindTooltip(`${p.flaeche.toLocaleString('de-DE')} m²` + (p.nebengebaeude ? ', Garage/Schuppen' : p.bebaut ? ', bebaut' : ''));
  }
}).addTo(map);
const merkEbene = L.layerGroup().addTo(map);
map.on('click', e => { if (map.getZoom() < 15) map.setView(e.latlng, 17); else waehle(e.latlng.lat, e.latlng.lng); });

$('#luecken').addEventListener('click', async () => {
  const knopf = $('#luecken'), s = $('#status');
  if (map.getZoom() < 15) { s.textContent = 'Bitte näher heranzoomen, etwa auf einen Ortsteil.'; return; }
  const b = map.getBounds();
  knopf.disabled = true; s.textContent = 'Suche unbebaute Flurstücke …';
  try {
    const d = await api(`luecken?bbox=${[b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map(x => x.toFixed(6))}`);
    lueckenEbene.clearLayers().addData(d);
    const n = d.features.length;
    s.textContent = n ? `${n} unbebaute Flurstücke. Zum Bewerten antippen.` : 'Keine Baulücken zwischen 250 und 2.000 m² in diesem Ausschnitt.';
  } catch (e) { s.textContent = e.message; }
  knopf.disabled = false;
});

/* ---------- Inserat auf der Karte finden ---------- */
const bboxText = () => { const b = map.getBounds(); return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map(x => x.toFixed(6)); };
$('#inserat').addEventListener('click', () => {
  if (laufend) laufend.abort();
  aktuell = null; auswahl.clearLayers();
  const m2 = el('input', {inputmode: 'decimal', placeholder: 'z. B. 512', autocomplete: 'off'}), ca = el('input', {type: 'checkbox'});
  const knopf = el('button', {class: 'haupt'}, 'Im Ausschnitt suchen'), liste = el('div', {role: 'status'});
  $('#panel').replaceChildren(el('div', {class: 'stapel'}, el('h2', {}, 'Inserat auf der Karte finden'),
    el('p', {}, 'Inserate verschweigen oft die Adresse, nennen aber die Grundstücksfläche. Zoome auf den Ort oder Stadtteil aus dem Inserat und gib die Fläche ein. Das geht für unbebaute und bebaute Grundstücke.'),
    el('form', {class: 'stapel', onsubmit: async e => {
      e.preventDefault();
      const f = zahlAus(m2.value);
      if (!f) { liste.replaceChildren(el('p', {}, 'Bitte die Grundstücksfläche eingeben, nicht die Wohnfläche.')); return; }
      m2.blur(); knopf.disabled = true; liste.replaceChildren(el('p', {class: 'leise'}, 'Kataster wird durchsucht …'));
      try {
        const d = await api(`inserat?bbox=${bboxText()}&flaeche=${f}&ungefaehr=${ca.checked ? 1 : 0}`), n = d.features.length;
        lueckenEbene.clearLayers().addData(d); $('#status').textContent = '';
        liste.replaceChildren(el('p', {}, n ? `${n === 1 ? 'Ein Flurstück passt' : n + ' Flurstücke passen'}. Vergleiche Lage, Form und Luftbild mit dem Inserat.` :
          'Kein Flurstück passt. Versuche „ungefähr“ oder einen größeren Ausschnitt. Manche Angebote bestehen aus mehreren Flurstücken.'),
        ...d.features.map(({properties: p}) => el('button', {class: 'treffer', type: 'button', onclick: () => { map.setView([p.lat, p.lon], 18); waehle(p.lat, p.lon); }},
          el('strong', {}, `${p.gemarkung} ${p.nummer}`), el('div', {class: 'klein leise'}, `${p.flaeche.toLocaleString('de-DE')} m², ${p.bebaut ? 'bebaut: ' + p.gebaeude : 'unbebaut'}`))));
      } catch (x) { liste.replaceChildren(el('p', {}, x.message)); }
      knopf.disabled = false;
    }}, el('div', {class: 'felder'}, el('label', {class: 'breit'}, 'Grundstücksfläche laut Inserat (m²)', m2)), el('label', {class: 'haken'}, ca, 'Fläche ist nur ungefähr (± 3 %)'), knopf), liste));
  $('#panel').scrollTop = 0;
});

/* ---------- Suche ---------- */
$('#suche').addEventListener('submit', async ev => {
  ev.preventDefault();
  const q = $('#suchtext').value.trim(), ul = $('#treffer');
  if (q.length < 3) return;
  $('#suchtext').blur(); ul.hidden = false; ul.replaceChildren(el('li', {}, el('p', {}, 'Suche …')));
  try {
    const t = await api('suche?q=' + encodeURIComponent(q));
    if (!t.length) ul.replaceChildren(el('li', {}, el('p', {}, 'Nichts gefunden. Ort und Straße prüfen.')));
    else ul.replaceChildren(...t.map(x => el('li', {}, el('button', {type: 'button', onclick: () => {
      ul.hidden = true; zeige('karte'); map.setView([x.lat, x.lon], 17);
    }}, x.name))), el('li', {}, el('p', {class: 'klein'}, 'Adresssuche: © OpenStreetMap-Mitwirkende')));
  } catch (e) { ul.replaceChildren(el('li', {}, el('p', {}, e.message))); }
});
document.addEventListener('click', e => { if (!e.target.closest('#suche')) $('#treffer').hidden = true; });

/* ---------- Bewertung ---------- */
let aktuell = null, laufend = null;
function leeresPanel() {
  $('#panel').replaceChildren(el('div', {class: 'stapel'},
    el('h2', {}, 'Grundstück auswählen'),
    el('p', {}, 'Tippe ein Flurstück auf der Karte an. Die App fragt die amtlichen Karten ab und gibt eine Note von 0 bis 10.'),
    el('p', {}, '„Baulücken suchen“ markiert unbebaute Flurstücke im sichtbaren Ausschnitt.'),
    el('p', {class: 'leise'}, 'Ob ein unbebautes Grundstück verkauft wird, steht in keiner amtlichen Karte. Angebote aus Inseraten trägst du nach dem Antippen mit Preis und Link ein.')));
}
async function waehle(lat, lon) {
  if (laufend) laufend.abort();
  const lauf = laufend = new AbortController();
  aktuell = null; auswahl.clearLayers();
  $('#panel').replaceChildren(el('p', {class: 'leise'}, 'Amtliche Karten werden abgefragt. Das dauert bis zu 15 Sekunden …'));
  $('#panel').scrollTop = 0;
  try {
    const d = await api(`analyse?lat=${lat.toFixed(6)}&lon=${lon.toFixed(6)}`, {signal: lauf.signal});
    if (lauf !== laufend) return;
    aktuell = d;
    auswahl.addData(d.flurstueck.geometrie);
    zeichnePanel();
  } catch (e) {
    if (e.name === 'AbortError' || lauf !== laufend) return;
    $('#panel').replaceChildren(el('div', {class: 'stapel'}, el('h2', {}, 'Das hat nicht geklappt'), el('p', {}, e.message),
      el('button', {onclick: () => waehle(lat, lon)}, 'Erneut versuchen')));
  }
}
function kopfNote(g) {
  return [el('div', {class: 'zahl ' + g.stufe}, g.note == null ? '–' : note1(g.note), el('small', {}, ' / 10')),
    el('div', {}, el('strong', {class: g.stufe}, STUFE[g.stufe]),
      el('div', {class: 'klein leise'}, `${g.geprueft} von ${g.von} Punkten geprüft` + (g.vorlaeufig ? ', Note vorläufig' : '')),
      g.grund && el('div', {class: 'klein'}, 'Gedeckelt durch: ' + g.grund))];
}
function kriterium(key, k) {
  const st = stufe(k.note), voll = k.note == null ? 0 : Math.round(k.note);
  return el('div', {class: 'krit'},
    el('div', {class: 'kopf'}, el('span', {}, k.name), el('span', {class: 'wert ' + st}, k.note == null ? 'offen' : note1(k.note) + ' / 10')),
    el('div', {class: 'skala ' + st, 'aria-hidden': 'true'}, Array.from({length: 10}, (_, i) => el('i', {class: i < voll ? 'an' : ''}))),
    el('div', {class: 'klein'}, k.text), k.quelle && el('div', {class: 'klein leise'}, 'Quelle: ' + k.quelle));
}
function auskunftWahl(key, name) {
  const s = el('select', {'aria-label': 'Auskunft zu ' + name, onchange: () => {
    if (s.value) aktuell.angaben.auskunft[key] = s.value; else delete aktuell.angaben.auskunft[key];
    rechne();
  }}, [['', 'Auskunft eintragen …'], ['gut', 'Auskunft: unauffällig'], ['einschraenkung', 'Auskunft: mit Einschränkungen'], ['kritisch', 'Auskunft: kritisch']]
    .map(([v, t]) => el('option', {value: v, selected: (aktuell.angaben.auskunft[key] || '') === v}, t)));
  return s;
}
const zahlAus = t => {
  t = String(t).replace(/[^\d.,]/g, '');
  if (!t) return null;
  if (t.includes(',')) t = t.replace(/\./g, '').replace(',', '.');
  else if (/^\d{1,3}(\.\d{3})+$/.test(t)) t = t.replace(/\./g, '');
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
};
function feld(key, name, {zahl = true, ph = '', breit = false} = {}) {
  const v = aktuell.angaben[key];
  const i = el(key === 'notiz' ? 'textarea' : 'input', {inputmode: zahl ? 'decimal' : key === 'link' ? 'url' : null, placeholder: ph, autocomplete: 'off', oninput: () => {
    aktuell.angaben[key] = zahl ? zahlAus(i.value) : i.value;
    if (zahl) rechne();
  }});
  i.value = v == null ? '' : zahl ? v.toLocaleString('de-DE', {maximumFractionDigits: 2}) : v;
  i.dataset.key = key;
  return el('label', {class: breit ? 'breit' : ''}, name, i);
}
let rechenTimer, rechenNr = 0;
function rechne() {
  clearTimeout(rechenTimer);
  const ziel = aktuell;
  rechenTimer = setTimeout(async () => {
    const nr = ++rechenNr;
    try {
      const r = await api('bewerten', {method: 'POST', body: {karten: ziel.karten, angaben: ziel.angaben}});
      if (ziel !== aktuell || nr !== rechenNr) return;
      Object.assign(aktuell, r);
      zeichneErgebnis();
    } catch (e) { const m = $('#meldung'); if (m) m.textContent = e.message; }
  }, 300);
}
function zeichneErgebnis() {
  const d = aktuell;
  $('#note').replaceChildren(...kopfNote(d.gesamt).filter(Boolean));
  const liste = $('#kriterien');
  // Auswahlfelder nicht neu bauen, sonst verlieren sie auf dem iPad den Fokus
  for (const [key, k] of Object.entries(d.kriterien)) {
    const alt = liste.querySelector(`[data-k="${key}"]`), neu = kriterium(key, k);
    neu.dataset.k = key;
    const wahl = alt && alt.querySelector('select') || (ERFRAGBAR.includes(key) ? auskunftWahl(key, k.name) : null);
    if (alt) { while (alt.firstChild && alt.firstChild !== wahl) alt.firstChild.remove(); alt.prepend(...neu.childNodes); }
    else { if (wahl) neu.append(wahl); liste.append(neu); }
  }
  const kb = $('#kosten');
  if (!d.kosten) { kb.replaceChildren(el('p', {class: 'leise'}, 'Trage den Bodenrichtwert ein, dann erscheint hier die Kostenschätzung.')); return; }
  kb.replaceChildren(el('table', {}, el('tbody', {}, d.kosten.posten.map(p => el('tr', {}, el('td', {}, p.name), el('td', {class: 'r'}, euro(p.betrag)))),
    el('tr', {class: 'summe'}, el('td', {}, 'Summe ohne Hausbau'), el('td', {class: 'r'}, euro(d.kosten.summe))))),
  ...(d.kosten.basis === 'angebot' && d.kosten.nach_richtwert ? [el('p', {class: 'klein leise'}, `Zum Vergleich: Grundstück nach Bodenrichtwert ${euro(d.kosten.nach_richtwert)}.`)] : []));
}
function zeichnePanel() {
  const d = aktuell, f = d.flurstueck, v = d.vorschlag, stuttgart = f.gemeinde_id === 8111000;
  const vorschlag = v && !d.angaben.richtwert ? el('p', {class: 'klein breit'}, `${v.richtwert.toLocaleString('de-DE')} €/m² hast du ${v.meter} m entfernt eingetragen. `,
    el('button', {class: 'text', type: 'button', onclick: e => { d.angaben.richtwert = v.richtwert; $('[data-key=richtwert]').value = v.richtwert.toLocaleString('de-DE'); e.target.closest('p').remove(); rechne(); }}, 'Übernehmen')) : null;
  $('#panel').replaceChildren(
    el('h2', {}, `${f.gemarkung}, Flurstück ${f.nummer}`),
    el('p', {class: 'leise'}, [f.gemeinde !== f.gemarkung && f.gemeinde, `${f.flaeche.toLocaleString('de-DE')} m²`, `im Mittel ${f.breite} m breit`, f.bebaut == null ? null : f.bebaut ? 'bebaut' : 'unbebaut'].filter(Boolean).join(' · ')),
    el('div', {class: 'gesamt', id: 'note'}),
    ...(d.fehler.length ? [el('p', {class: 'hinweis klein'}, 'Nicht erreichbar: ' + d.fehler.join(', ') + '. ', el('button', {class: 'text', onclick: () => waehle(f.lat, f.lon)}, 'Erneut abfragen'))] : []),
    ...d.hinweise.map(h => el('p', {class: 'hinweis klein'}, h)),
    el('div', {class: 'block stapel'}, el('h3', {}, 'Kosten'),
      el('p', {class: 'klein'}, 'Den Bodenrichtwert gibt es nur im Portal: ', el('a', {href: stuttgart ? 'https://www.stuttgart.de/bodenrichtwerte' : BORIS, target: '_blank', rel: 'noopener'}, stuttgart ? 'Bodenrichtwerte der Stadt Stuttgart' : 'BORIS-BW öffnen'), `, dort nach ${f.gemarkung}, Flurstück ${f.nummer} suchen und den Wert hier eintragen.`),
      el('div', {class: 'felder'}, feld('richtwert', 'Bodenrichtwert (€/m²)', {ph: 'z. B. 650'}), feld('kaufpreis', 'Angebotspreis (€)', {ph: 'falls bekannt'}), vorschlag),
      el('div', {id: 'kosten'}),
      el('details', {}, el('summary', {}, 'Annahmen anpassen'), el('div', {class: 'felder'},
        feld('flaeche', 'Fläche (m²)'), feld('grunderwerbsteuer', 'Grunderwerbsteuer (%)', {ph: '5'}), feld('notar', 'Notar, Grundbuch (%)', {ph: '2'}),
        feld('makler', 'Makler (%)', {ph: '0'}), feld('erschliessung', 'Erschließung (€/m²)', {ph: '0, falls erschlossen'}), feld('sonstiges', 'Vermessung, Gutachten (€)', {ph: '5.000'})))),
    el('div', {class: 'block stapel'}, el('h3', {}, 'Wird es gerade angeboten?'), portalBlock(d)),
    el('div', {class: 'block'}, el('h3', {}, 'Die 12 Prüfpunkte'), el('div', {id: 'kriterien'})),
    el('div', {class: 'block stapel'}, el('h3', {}, 'Merken'), el('div', {class: 'felder'},
      feld('titel', 'Bezeichnung', {zahl: false, breit: true, ph: `${f.gemarkung} ${f.nummer}`}), feld('link', 'Link zum Inserat', {zahl: false, breit: true}), feld('notiz', 'Notiz', {zahl: false, breit: true})),
      el('div', {class: 'aktionen'}, el('button', {class: 'haupt', id: 'merken', onclick: merken}, d.gemerkt ? 'Änderungen speichern' : 'In Merkliste speichern'), el('span', {id: 'meldung', role: 'status', class: 'klein'}))),
    el('p', {class: 'block klein leise'}, 'Orientierung aus öffentlichen Karten, keine Rechtsauskunft und kein Wertgutachten. Verbindlich sind Bauvoranfrage und Auskünfte der Ämter.'));
  zeichneErgebnis();
}
async function merken() {
  const k = $('#merken'), m = $('#meldung'), d = aktuell;
  k.disabled = true;
  try {
    d.gemerkt = (await api('merkliste', {method: 'POST', body: {flurstueck: d.flurstueck, karten: d.karten, angaben: d.angaben, hinweise: d.hinweise}})).id;
    if (d === aktuell) { m.textContent = 'Gespeichert.'; k.textContent = 'Änderungen speichern'; }
    ladeMarker();
  } catch (e) { m.textContent = e.message; }
  k.disabled = false;
}

/* ---------- Portale ---------- */
function portalBlock(d) {
  const f = d.flurstueck, ziel = el('div', {class: 'stapel'});
  d.angaben.portale = d.angaben.portale || {};
  let art = f.bebaut ? 'haus' : 'grundstueck', daten = null;
  const zeichne = () => ziel.replaceChildren(
    el('div', {class: 'umschalter', role: 'group', 'aria-label': 'Art der Suche'}, [['grundstueck', 'Grundstück'], ['haus', 'Haus mit Grundstück']].map(([k, t]) =>
      el('button', {type: 'button', 'aria-pressed': String(art === k), onclick: () => { art = k; zeichne(); }}, t))),
    el('p', {class: 'klein'}, 'Gesucht wird rund um ', el('strong', {}, [daten.adresse.strasse, [daten.adresse.plz, daten.adresse.ort].filter(Boolean).join(' '), daten.adresse.ortsteil].filter(Boolean).join(', ')), `. Achte auf ${f.flaeche.toLocaleString('de-DE')} m² Grundstücksfläche.`),
    el('ul', {class: 'portale'}, daten[art].map(p => {
      const alt = d.angaben.portale[p.key], datum = el('div', {class: 'klein leise'}, alt ? 'geprüft am ' + new Date(alt.datum).toLocaleDateString('de-DE') : '');
      const s = el('select', {'aria-label': 'Ergebnis ' + p.name, onchange: () => {
        if (s.value) { d.angaben.portale[p.key] = {stand: s.value, datum: new Date().toISOString().slice(0, 10)}; datum.textContent = 'geprüft heute'; }
        else { delete d.angaben.portale[p.key]; datum.textContent = ''; }
        if (s.value === 'gefunden') $('#meldung').textContent = 'Trage Preis und Link ein und speichere.';
      }}, [['', 'Offen'], ['nichts', 'Nichts gefunden'], ['gefunden', 'Gefunden']].map(([v, t]) => el('option', {value: v, selected: (alt ? alt.stand : '') === v}, t)));
      return el('li', {}, el('div', {}, el('a', {href: p.url, target: '_blank', rel: 'noopener noreferrer'}, p.name), el('div', {class: 'klein leise'}, p.hinweis)), el('div', {}, s, datum));
    })),
    el('p', {class: 'klein leise'}, 'Die Portale verbieten automatisches Auslesen in der Regel. Deshalb öffnest du die fertigen Suchen selbst und hältst das Ergebnis hier fest; es wird mit „Speichern“ in der Merkliste abgelegt.'));
  const lade = async () => {
    ziel.replaceChildren(el('p', {class: 'leise'}, 'Adresse wird ermittelt …'));
    try { daten = await api(`portale?lon=${f.lon}&lat=${f.lat}&flaeche=${f.flaeche}`); zeichne(); }
    catch (e) { ziel.replaceChildren(el('p', {}, e.message), el('button', {type: 'button', onclick: lade}, 'Erneut versuchen')); }
  };
  ziel.append(el('p', {class: 'klein'}, 'Fertige Suchen für ImmoScout24, Immowelt, Kleinanzeigen und weitere, passend zu Lage und Art des Grundstücks.'), el('button', {type: 'button', onclick: lade}, 'Auf Portalen nachsehen'));
  return ziel;
}

/* ---------- Merkliste ---------- */
const titel = m => m.angaben.titel || `${m.flurstueck.gemarkung} ${m.flurstueck.nummer}`;
async function ladeMarker() {
  const liste = await api('merkliste').catch(() => null);
  if (!liste) return null;
  merkEbene.clearLayers();
  for (const m of liste) L.circleMarker([m.flurstueck.lat, m.flurstueck.lon], {radius: 8, color: '#fff', weight: 2, fillColor: '#b93d26', fillOpacity: 1})
    .bindTooltip(document.createTextNode(titel(m)).textContent.replace(/[<&]/g, c => c === '<' ? '&lt;' : '&amp;'))
    .on('click', e => { L.DomEvent.stop(e); waehle(m.flurstueck.lat, m.flurstueck.lon); }).addTo(merkEbene);
  return liste;
}
async function zeigeMerkliste() {
  const ziel = $('#tab-merkliste'), liste = await ladeMarker();
  const seite = el('div', {class: 'seite'}, el('h2', {}, 'Merkliste'));
  ziel.replaceChildren(seite);
  if (!liste) { seite.append(el('p', {}, 'Die Merkliste konnte nicht geladen werden.')); return; }
  if (!liste.length) { seite.append(el('p', {class: 'leise'}, 'Noch leer. Wähle ein Flurstück auf der Karte und speichere es, dann kannst du hier vergleichen.')); return; }
  liste.sort((a, b) => (b.gesamt.note ?? -1) - (a.gesamt.note ?? -1));
  seite.append(el('p', {class: 'leise'}, 'Beste Note zuerst. Jeder Balken steht für einen der 12 Prüfpunkte, gestrichelt heißt offen.'),
    el('div', {class: 'rollen'}, el('table', {}, el('thead', {}, el('tr', {}, ['Grundstück', 'Note', 'Prüfpunkte'].map(t => el('th', {}, t)), ['Fläche', 'Gesamtkosten'].map(t => el('th', {class: 'r'}, t)), el('th', {}))),
      el('tbody', {}, liste.map(m => el('tr', {},
        el('td', {}, el('button', {class: 'link', onclick: () => { zeige('karte'); map.setView([m.flurstueck.lat, m.flurstueck.lon], 18); waehle(m.flurstueck.lat, m.flurstueck.lon); }}, titel(m)),
          el('div', {class: 'klein leise'}, m.flurstueck.gemeinde), m.angaben.link && el('a', {class: 'klein', href: m.angaben.link, target: '_blank', rel: 'noopener'}, 'Inserat')),
        el('td', {}, el('strong', {class: m.gesamt.stufe}, m.gesamt.note == null ? '–' : note1(m.gesamt.note)), el('div', {class: 'klein leise'}, `${m.gesamt.geprueft}/${m.gesamt.von} geprüft`)),
        el('td', {}, el('div', {class: 'punkte', role: 'img', 'aria-label': Object.values(m.kriterien).map(k => `${k.name}: ${k.note ?? 'offen'}`).join(', ')}, Object.values(m.kriterien).map(k => el('i', {class: stufe(k.note), title: `${k.name}: ${k.note == null ? 'offen' : note1(k.note)}`})))),
        el('td', {class: 'r'}, `${(m.angaben.flaeche ?? m.flurstueck.flaeche).toLocaleString('de-DE')} m²`),
        el('td', {class: 'r'}, m.kosten ? euro(m.kosten.summe) : 'Richtwert fehlt'),
        el('td', {class: 'r'}, loeschKnopf('merkliste', m.id, titel(m), zeigeMerkliste))))))));
}
function loeschKnopf(art, id, name, danach) {
  return el('button', {class: 'text', 'aria-label': name + ' löschen', onclick: async () => {
    if (!confirm(`„${name}“ löschen?`)) return;
    try { await api(`${art}/${id}`, {method: 'DELETE'}); } catch (e) { alert(e.message); }
    danach();
  }}, 'Löschen');
}

/* ---------- Gemeinden ---------- */
const STATUS = {beobachten: 'Beobachten', angefragt: 'Angefragt', warteliste: 'Auf Warteliste', keine: 'Keine Plätze'};
async function zeigeKommunal(meldung = '') {
  const ziel = $('#tab-kommunal');
  let liste, namen = [];
  try { liste = await api('kommunal'); namen = await fetch('/static/gemeinden.json').then(r => r.json()); } catch (e) { if (!liste) { ziel.replaceChildren(el('p', {}, e.message)); return; } }
  const g = el('input', {list: 'gemeinden', required: true, autocomplete: 'off'}), s = el('select', {}, Object.entries(STATUS).map(([v, t]) => el('option', {value: v}, t))), l = el('input', {inputmode: 'url', placeholder: 'Seite der Bauplatzvergabe, falls bekannt', autocomplete: 'off'});
  const m = el('p', {role: 'status', class: 'klein'}, meldung);
  const sichern = async (x, text) => { try { await api('kommunal', {method: 'POST', body: x}); zeigeKommunal(text); } catch (e) { m.textContent = e.message; } };
  const suche = (name, was) => 'https://duckduckgo.com/?q=' + encodeURIComponent(`${was} ${name} Baden-Württemberg`);
  ziel.replaceChildren(el('div', {class: 'seite'}, el('h2', {}, 'Bauplätze der Gemeinden'),
    el('p', {class: 'leise'}, 'Viele Gemeinden vergeben Bauplätze selbst, oft über Bewerbungsfristen und Wartelisten. Sammle hier die Orte, die für euch infrage kommen.'),
    el('form', {onsubmit: e => { e.preventDefault(); sichern({gemeinde: g.value, status: s.value, link: l.value}, `${g.value} gespeichert.`); }},
      el('label', {}, 'Gemeinde', g), el('label', {}, 'Stand', s), el('label', {}, 'Link', l), el('button', {class: 'haupt'}, 'Hinzufügen')),
    el('datalist', {id: 'gemeinden'}, [...new Set(namen.map(n => n[1]))].sort((a, b) => a.localeCompare(b, 'de')).map(n => el('option', {value: n}))), m,
    liste.length ? el('div', {class: 'rollen'}, el('table', {}, el('thead', {}, el('tr', {}, ['Gemeinde', 'Stand', 'Notiz', 'Nachsehen', ''].map(t => el('th', {}, t)))),
      el('tbody', {}, liste.map(x => {
        const daten = {gemeinde: x.gemeinde, status: x.status, link: x.link, notiz: x.notiz};
        const st = el('select', {'aria-label': 'Stand ' + x.gemeinde, onchange: () => { daten.status = st.value; sichern(daten, 'Gespeichert.'); }}, Object.entries(STATUS).map(([v, t]) => el('option', {value: v, selected: v === x.status}, t)));
        const n = el('input', {'aria-label': 'Notiz ' + x.gemeinde, placeholder: 'z. B. Frist bis …', onchange: () => { daten.notiz = n.value; sichern(daten, 'Gespeichert.'); }}); n.value = x.notiz;
        return el('tr', {}, el('td', {}, el('strong', {}, x.gemeinde)), el('td', {}, st), el('td', {}, n),
          el('td', {class: 'klein'}, x.link && [el('a', {href: x.link, target: '_blank', rel: 'noopener'}, 'Vergabeseite'), el('br')], el('a', {href: suche(x.gemeinde, 'Bauplätze Bauplatzvergabe'), target: '_blank', rel: 'noopener'}, 'Bauplätze suchen'), el('br'), el('a', {href: suche(x.gemeinde, 'Baupilot Bauplatz'), target: '_blank', rel: 'noopener'}, 'Auf Baupilot suchen')),
          el('td', {class: 'r'}, loeschKnopf('kommunal', x.id, x.gemeinde, zeigeKommunal.bind(null, ''))));
      })))) : el('p', {class: 'leise'}, 'Noch keine Gemeinde eingetragen.')));
}

/* ---------- Ansichten ---------- */
function zeige(tab) {
  for (const t of ['karte', 'merkliste', 'kommunal']) $('#tab-' + t).hidden = t !== tab;
  document.querySelectorAll('nav button').forEach(b => b.setAttribute('aria-pressed', b.dataset.tab === tab));
  if (tab === 'karte') map.invalidateSize();
  if (tab === 'merkliste') zeigeMerkliste();
  if (tab === 'kommunal') zeigeKommunal();
}
document.querySelectorAll('nav button').forEach(b => b.addEventListener('click', () => zeige(b.dataset.tab)));
leeresPanel(); ladeMarker();
