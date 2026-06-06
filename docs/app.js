/* ─────────────────────────────────────────────────────────────
   Texas Soil Atlas — app.js
   Step 3: 3D toggle · HexagonLayer extrusion · Orbit camera
   ───────────────────────────────────────────────────────────── */

/* ═══ CONFIGURATION ════════════════════════════════════════════ */

const CFG = {
  center:    [-99.5, 31.0],
  zoom:       5.8,
  minZoom:    4.5,
  maxZoom:   15,
  maxBounds: [[-109.0, 23.5], [-91.0, 38.5]],

  basemapTiles: [
    'https://gis.apfo.usda.gov/arcgis/rest/services/NAIP/USDA_CONUS_PRIME/ImageServer/tile/{z}/{y}/{x}',
  ],
  boundaryPath: 'data/texas_boundary.geojson',
  soilBinPath:  'data/texas_soil.bin',

  maskColor:   '#080A0D',
  maskOpacity: 0.84,
  borderColor: 'rgba(155, 200, 255, 0.78)',
  borderWidth: 1.5,
  borderBlur:  0.4,

  pointRadius:      700,   // metres
  pointMinPixels:   2,
  pointMaxPixels:   16,
  pointOpacity:     1.0,

  // 3D mode
  hex3DRadius:      5000,  // metres — 5 km cells ≈ 7–10 k hexagons over TX
  hex3DElevScale:   250,   // ×1000 m elevRange → max ~250 km at highest value
  hex3DPitch:       52,
  hex3DBearing:    -18,
  hex3DZoomDelta:  -0.6,
  hex3DTransition:  1000,  // ms
};

/* Layer definitions — order = display order in panel */
const SOIL_CLASS_NAMES = ['Very Poor', 'Poor', 'Moderate', 'Good', 'Excellent'];

const LAYER_DEFS = [
  {
    key: 'soil_index', label: 'Soil Quality Index', unit: '0–100',
    colIdx: 8,
    interp: d3.interpolateRdYlGn,
    domain: [0, 100],
    fmt: v => v.toFixed(1),
  },
  {
    key: 'soc', label: 'Organic Carbon', unit: 'g/kg',
    colIdx: 7,
    interp: d3.interpolateYlGn,
    domain: null,   // computed from data
    fmt: v => v.toFixed(2),
  },
  {
    key: 'phh2o', label: 'Soil pH', unit: 'pH',
    colIdx: 6,
    interp: t => d3.interpolateBrBG(1 - t),   // brown=alkaline, teal=acidic
    domain: [5.0, 9.5],
    fmt: v => v.toFixed(2),
  },
  {
    key: 'clay', label: 'Clay Content', unit: '%',
    colIdx: 3,
    interp: d3.interpolateBlues,
    domain: null,
    fmt: v => v.toFixed(1) + '%',
  },
  {
    key: 'sand', label: 'Sand Content', unit: '%',
    colIdx: 4,
    interp: d3.interpolateOranges,
    domain: null,
    fmt: v => v.toFixed(1) + '%',
  },
  {
    key: 'silt', label: 'Silt Content', unit: '%',
    colIdx: 5,
    interp: d3.interpolatePurples,
    domain: null,
    fmt: v => v.toFixed(1) + '%',
  },
  {
    key: 'bdod', label: 'Bulk Density', unit: 'g/cm³',
    colIdx: 2,
    interp: t => d3.interpolateRdYlGn(1 - t),  // low density = green = good
    domain: [0.9, 1.85],
    fmt: v => v.toFixed(3),
  },
];

const LAYER_MAP = Object.fromEntries(LAYER_DEFS.map(d => [d.key, d]));

/* ═══ STATE ═════════════════════════════════════════════════════ */

let soilData = null;   // { rawData, nPoints, nCols, positions, indices, lonIdx, latIdx }
let deckOverlay = null;
let activeLayerKey = 'soil_index';
let is3D = false;
let dataVisible = true;

/* ═══ LOADING VEIL ══════════════════════════════════════════════ */

const veil = document.createElement('div');
veil.id = 'loading-veil';
veil.innerHTML = `
  <div class="veil-inner">
    <div class="veil-eyebrow">Interactive Soil Map</div>
    <div class="veil-title">Texas Soil<br>Atlas</div>
    <div class="veil-sub">SoilGrids 2.0 &nbsp;·&nbsp; WorldClim &nbsp;·&nbsp; USGS NAIP</div>
    <div class="veil-divider"></div>
    <div class="veil-status">
      <div class="loading-label" id="veil-label">Initialising…</div>
      <div class="loading-bar"></div>
    </div>
  </div>
`;
document.body.appendChild(veil);

function setVeilLabel(txt) {
  document.getElementById('veil-label').textContent = txt;
}

function hideVeil() {
  const panel = document.getElementById('panel');
  panel.classList.add('panel-reveal');
  veil.classList.add('fade-out');
  setTimeout(() => {
    veil.remove();
    setTimeout(() => panel.classList.remove('panel-reveal'), 100);
  }, 650);
}

/* ═══ MAP ════════════════════════════════════════════════════════ */

window._map = null;

const map = new maplibregl.Map({
  container: 'map',
  style: buildBaseStyle(),
  center:    CFG.center,
  zoom:      CFG.zoom,
  minZoom:   CFG.minZoom,
  maxZoom:   CFG.maxZoom,
  maxBounds: CFG.maxBounds,
  pitchWithRotate: true,
  dragRotate: false,
  maxPitch:  80,        // allow near-horizon tilt (default is 60)
  bearingSnap: 0,       // no north-snap — full 360° feels unrestricted
  attributionControl: false,
  hash: false,
});

window._map = map;

function buildBaseStyle() {
  return {
    version: 8,
    glyphs: 'https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf',
    sources: {
      naip: {
        type: 'raster',
        tiles: CFG.basemapTiles,
        tileSize: 256,
        maxzoom: 16,
      },
    },
    layers: [{
      id: 'naip-satellite',
      type: 'raster',
      source: 'naip',
      paint: {
        'raster-opacity':        0.70,
        'raster-brightness-max': 0.78,
        'raster-saturation':    -0.35,
      },
    }],
  };
}

/* ═══ MAP LOAD ═══════════════════════════════════════════════════ */

map.on('load', async () => {
  try {
    setVeilLabel('Loading boundary…');
    const boundary = await loadBoundary();
    addMask(boundary);
    addBorder(boundary);

    setVeilLabel('Loading soil data…');
    soilData = await loadSoilBinary(CFG.soilBinPath);

    setVeilLabel('Building layers…');
    initDeck();
    initPanel();
    init3DButton();
    initDataButton();
    setActiveLayer('soil_index');
    setupHUD();
    hideVeil();

  } catch (err) {
    console.error('Init failed:', err);
    setVeilLabel('Error — see console');
    setTimeout(hideVeil, 3000);
  }
});

/* ═══ BOUNDARY / MASK / BORDER ══════════════════════════════════ */

async function loadBoundary() {
  const resp = await fetch(CFG.boundaryPath);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}

function buildInverseMask(geojson) {
  const worldRing = [[-180,-90],[180,-90],[180,90],[-180,90],[-180,-90]];
  const geom = geojson.features[0].geometry;
  let rings = [];
  if (geom.type === 'Polygon') rings = geom.coordinates;
  else for (const poly of geom.coordinates) rings = rings.concat(poly);
  return {
    type: 'Feature',
    geometry: { type: 'Polygon', coordinates: [worldRing, ...rings.map(r => [...r].reverse())] },
    properties: {},
  };
}

function addMask(boundary) {
  map.addSource('tx-mask-src', {
    type: 'geojson',
    data: { type: 'FeatureCollection', features: [buildInverseMask(boundary)] },
  });
  map.addLayer({
    id: 'tx-mask', type: 'fill', source: 'tx-mask-src',
    paint: { 'fill-color': CFG.maskColor, 'fill-opacity': CFG.maskOpacity },
  });
}

function addBorder(boundary) {
  map.addSource('tx-boundary-src', { type: 'geojson', data: boundary });
  map.addLayer({
    id: 'tx-border-glow', type: 'line', source: 'tx-boundary-src',
    paint: { 'line-color': CFG.borderColor, 'line-width': 4, 'line-blur': 4, 'line-opacity': 0.20 },
  });
  map.addLayer({
    id: 'tx-border', type: 'line', source: 'tx-boundary-src',
    paint: { 'line-color': CFG.borderColor, 'line-width': CFG.borderWidth, 'line-blur': CFG.borderBlur },
  });
}

/* ═══ BINARY DATA LOADER ════════════════════════════════════════ */

async function loadSoilBinary(url) {
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`HTTP ${resp.status} fetching soil data`);
  const buf = await resp.arrayBuffer();

  const magic = new TextDecoder().decode(new Uint8Array(buf, 0, 8));
  if (magic !== 'TXSOIL01') throw new Error(`Bad magic: ${magic}`);

  const view    = new DataView(buf);
  const nPoints = view.getUint32(8,  true);
  const nCols   = view.getUint32(12, true);
  const nameLen = view.getUint32(16, true);

  const cols = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 20, nameLen)));

  // Float32Array requires aligned offset — slice creates new aligned buffer
  const rawData = new Float32Array(buf.slice(20 + nameLen));

  // Resolve column indices from the binary's own header — immune to column order changes
  for (const def of LAYER_DEFS) {
    const idx = cols.indexOf(def.key);
    if (idx < 0) throw new Error(`Column '${def.key}' not found in binary (cols: ${cols})`);
    def.colIdx = idx;
  }

  // Pre-compute flat position array (lon, lat × N) — used by Deck.gl
  const lonIdx = cols.indexOf('lon');
  const latIdx = cols.indexOf('lat');
  const positions = new Float32Array(nPoints * 2);
  for (let i = 0; i < nPoints; i++) {
    positions[i * 2]     = rawData[i * nCols + lonIdx];
    positions[i * 2 + 1] = rawData[i * nCols + latIdx];
  }

  // Index array for picking
  const indices = new Int32Array(nPoints);
  for (let i = 0; i < nPoints; i++) indices[i] = i;

  // Compute domains for layers where domain: null
  for (const def of LAYER_DEFS) {
    if (def.domain !== null) continue;
    let lo = Infinity, hi = -Infinity, sum = 0;
    for (let i = 0; i < nPoints; i++) {
      const v = rawData[i * nCols + def.colIdx];
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      sum += v;
    }
    def.domain = [lo, hi];
    def.mean   = sum / nPoints;
  }

  // Pre-bake 256-entry colour LUTs per layer
  for (const def of LAYER_DEFS) {
    def.lut = bakeLUT(def.interp, 256);
    // Compute stats
    let lo = Infinity, hi = -Infinity, sum = 0;
    for (let i = 0; i < nPoints; i++) {
      const v = rawData[i * nCols + def.colIdx];
      if (v < lo) lo = v;
      if (v > hi) hi = v;
      sum += v;
    }
    def.stats = { min: lo, max: hi, mean: sum / nPoints };
  }

  return { rawData, nPoints, nCols, positions, indices, cols, lonIdx, latIdx };
}

function bakeLUT(interp, steps) {
  const lut = new Uint8Array(steps * 3);
  for (let i = 0; i < steps; i++) {
    const c = d3.rgb(interp(i / (steps - 1)));
    lut[i * 3]     = c.r;
    lut[i * 3 + 1] = c.g;
    lut[i * 3 + 2] = c.b;
  }
  return lut;
}

/* ═══ DECK.GL ════════════════════════════════════════════════════ */

function initDeck() {
  if (!deck.MapboxOverlay) {
    console.error('deck.MapboxOverlay not found — check CDN version');
    return;
  }
  deckOverlay = new deck.MapboxOverlay({
    interleaved: false,
    layers: [],
    onHover: handleDeckHover,
  });
  map.addControl(deckOverlay);
}

function buildSoilLayer(layerKey) {
  const { rawData, nPoints, nCols, indices, lonIdx, latIdx } = soilData;
  const def  = LAYER_MAP[layerKey];
  const [lo, hi] = def.domain;
  const span = hi - lo || 1;
  const { lut } = def;
  const NC = nCols;

  return new deck.ScatterplotLayer({
    id: 'soil-layer',
    data: indices,   // Int32Array [0…N-1] — each element is a row index
    getPosition: (idx, { target }) => {
      target[0] = rawData[idx * NC + lonIdx];
      target[1] = rawData[idx * NC + latIdx];
      return target;
    },
    getFillColor: (idx, { target }) => {
      const val = rawData[idx * NC + def.colIdx];
      const t   = Math.max(0, Math.min(1, (val - lo) / span));
      const li  = Math.round(t * 255) * 3;
      target[0] = lut[li];
      target[1] = lut[li + 1];
      target[2] = lut[li + 2];
      target[3] = 255;
      return target;
    },
    getRadius:       CFG.pointRadius,
    radiusMinPixels: CFG.pointMinPixels,
    radiusMaxPixels: CFG.pointMaxPixels,
    opacity:         CFG.pointOpacity,
    pickable:        true,
    stroked:         false,
    filled:          true,
    parameters:      { depthTest: false },
    updateTriggers:  { getFillColor: [layerKey] },
  });
}

function setActiveLayer(layerKey) {
  activeLayerKey = layerKey;
  if (deckOverlay && dataVisible) {
    const layer = is3D ? build3DLayer(layerKey) : buildSoilLayer(layerKey);
    deckOverlay.setProps({ layers: [layer] });
  }
  updatePanel(layerKey);
}

/* ═══ PANEL ══════════════════════════════════════════════════════ */

function initPanel() {
  buildLayerList();
  initSectionToggles();
  initPanelToggle();
}

function buildLayerList() {
  const list = document.getElementById('layer-list');
  list.innerHTML = '';
  for (const def of LAYER_DEFS) {
    const item = document.createElement('div');
    item.className = 'layer-item';
    item.dataset.key = def.key;
    item.innerHTML = `
      <div class="layer-dot"></div>
      <span class="layer-label">${def.label}</span>
      <span class="layer-unit">${def.unit}</span>
    `;
    item.addEventListener('click', () => {
      setActiveLayer(def.key);
      document.querySelectorAll('.layer-item').forEach(el => el.classList.remove('active'));
      item.classList.add('active');
    });
    list.appendChild(item);
  }
}

function updatePanel(layerKey) {
  const def = LAYER_MAP[layerKey];
  const [lo, hi] = def.domain;

  // Highlight active layer item
  document.querySelectorAll('.layer-item').forEach(el =>
    el.classList.toggle('active', el.dataset.key === layerKey)
  );

  // Fade legend and stats during switch
  const fadeEls = document.querySelectorAll('#legend-canvas, .legend-tick, .legend-name, .stat-val');
  fadeEls.forEach(el => { el.style.opacity = '0'; });
  setTimeout(() => fadeEls.forEach(el => { el.style.opacity = ''; }), 160);

  // Legend gradient bar
  const canvas = document.getElementById('legend-canvas');
  const pw = canvas.parentElement.clientWidth || 240;
  canvas.width = pw;
  const ctx = canvas.getContext('2d');
  const grad = ctx.createLinearGradient(0, 0, pw, 0);
  const steps = 32;
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    grad.addColorStop(t, def.interp(t));
  }
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, pw, 8);

  // Legend ticks
  document.getElementById('legend-name').textContent = def.label;
  document.getElementById('legend-unit').textContent = def.unit;
  document.getElementById('legend-lo').textContent   = formatVal(lo, def);
  document.getElementById('legend-mid').textContent  = formatVal((lo + hi) / 2, def);
  document.getElementById('legend-hi').textContent   = formatVal(hi, def);

  // Stats
  const s = def.stats;
  document.getElementById('stat-min').textContent  = def.fmt(s.min);
  document.getElementById('stat-mean').textContent = def.fmt(s.mean);
  document.getElementById('stat-max').textContent  = def.fmt(s.max);
  document.getElementById('stat-n').textContent    =
    soilData.nPoints.toLocaleString() + ' pts';
}

function formatVal(v, def) {
  if (def.key === 'phh2o') return v.toFixed(1);
  if (def.unit === '%') return v.toFixed(0) + '%';
  return v.toFixed(1);
}

function initSectionToggles() {
  document.querySelectorAll('.p-section-hd').forEach(btn => {
    btn.addEventListener('click', () => {
      const section = btn.closest('.p-section');
      const body    = section.querySelector('.p-section-bd');
      const open    = section.classList.toggle('open');
      btn.setAttribute('aria-expanded', open);
      body.hidden = !open;
    });
  });
}

function initPanelToggle() {
  const toggle = document.getElementById('panel-toggle');
  const panel  = document.getElementById('panel');
  toggle.addEventListener('click', () => panel.classList.toggle('collapsed'));
}

/* ═══ TOOLTIP ════════════════════════════════════════════════════ */

const tooltipEl = document.getElementById('tooltip');
let tooltipVisible = false;

function handleDeckHover({ index, x, y }) {
  if (index < 0 || !soilData) {
    hideTooltip();
    return;
  }
  const { rawData, nCols } = soilData;
  const base = index * nCols;
  const lon  = rawData[base + 0];
  const lat  = rawData[base + 1];
  const vals = {
    bdod:       rawData[base + 2],
    clay:       rawData[base + 3],
    sand:       rawData[base + 4],
    silt:       rawData[base + 5],
    phh2o:      rawData[base + 6],
    soc:        rawData[base + 7],
    soil_index: rawData[base + 8],
    soil_class_id: rawData[base + 9],
  };
  showTooltip(vals, lon, lat, x, y);
}

function showTooltip(vals, lon, lat, x, y) {
  const className = SOIL_CLASS_NAMES[Math.round(vals.soil_class_id)] || '—';

  const rows = [
    { label: 'Soil Index',    val: vals.soil_index.toFixed(1),  unit: '',         key: 'soil_index' },
    { label: 'Org. Carbon',   val: vals.soc.toFixed(2),         unit: ' g/kg',    key: 'soc' },
    { label: 'pH',            val: vals.phh2o.toFixed(2),       unit: '',         key: 'phh2o' },
    { label: 'Clay',          val: vals.clay.toFixed(1),        unit: '%',        key: 'clay' },
    { label: 'Sand',          val: vals.sand.toFixed(1),        unit: '%',        key: 'sand' },
    { label: 'Silt',          val: vals.silt.toFixed(1),        unit: '%',        key: 'silt' },
    { label: 'Bulk Density',  val: vals.bdod.toFixed(3),        unit: ' g/cm³',   key: 'bdod' },
  ];

  const rowsHtml = rows.map(r => `
    <div class="tt-row">
      <span class="tt-label">${r.label}</span>
      <span class="tt-val${r.key === activeLayerKey ? ' highlighted' : ''}">${r.val}${r.unit}</span>
    </div>`).join('');

  tooltipEl.innerHTML = `
    <div class="tt-class">${className}</div>
    ${rowsHtml}
    <div class="tt-coords">${formatCoord(lon,'lon')} &nbsp; ${formatCoord(lat,'lat')}</div>
  `;

  positionTooltip(x, y);
  if (!tooltipVisible) {
    tooltipEl.classList.add('visible');
    tooltipVisible = true;
  }
}

function hideTooltip() {
  if (!tooltipVisible) return;
  tooltipEl.classList.remove('visible');
  tooltipVisible = false;
}

function positionTooltip(x, y) {
  const W = tooltipEl.offsetWidth  || 200;
  const H = tooltipEl.offsetHeight || 240;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const pad = 14;
  let tx = x + 16;
  let ty = y - H / 2;
  if (tx + W > vw - pad) tx = x - W - 16;
  if (ty < pad) ty = pad;
  if (ty + H > vh - pad) ty = vh - H - pad;
  tooltipEl.style.left = tx + 'px';
  tooltipEl.style.top  = ty + 'px';
}

/* ═══ COORDINATE HUD ════════════════════════════════════════════ */

function setupHUD() {
  const lonEl  = document.getElementById('hud-lon');
  const latEl  = document.getElementById('hud-lat');
  const zoomEl = document.getElementById('hud-zoom');

  const refresh = () => { zoomEl.textContent = map.getZoom().toFixed(2); };
  map.on('zoom', refresh);
  map.on('zoomend', refresh);
  refresh();

  map.on('mousemove', e => {
    const { lng, lat } = e.lngLat;
    lonEl.textContent = formatCoord(lng, 'lon');
    latEl.textContent = formatCoord(lat, 'lat');
    lonEl.classList.add('active');
    latEl.classList.add('active');
  });
  map.on('mouseleave', () => {
    lonEl.textContent = '—';
    latEl.textContent = '—';
    lonEl.classList.remove('active');
    latEl.classList.remove('active');
  });
}

function formatCoord(val, axis) {
  const abs  = Math.abs(val).toFixed(4);
  const sign = val < 0 ? '−' : '+';
  const pad  = axis === 'lon' ? abs.padStart(8, '0') : abs.padStart(7, '0');
  return `${sign}${pad}`;
}

/* ═══ 3D MODE ════════════════════════════════════════════════════ */

function build3DLayer(layerKey) {
  const { rawData, nPoints, nCols, indices, lonIdx, latIdx } = soilData;
  const def = LAYER_MAP[layerKey];
  const NC  = nCols;

  return new deck.HexagonLayer({
    id: 'soil-hex-3d',
    data: indices,
    getPosition: (i) => [rawData[i * NC + lonIdx], rawData[i * NC + latIdx]],
    getElevationWeight: (i) => rawData[i * NC + def.colIdx],
    getColorWeight:     (i) => rawData[i * NC + def.colIdx],
    elevationAggregation: 'MEAN',
    colorAggregation:     'MEAN',
    radius:         CFG.hex3DRadius,
    extruded:       true,
    elevationRange: [0, 1000],          // raw metres; multiplied by elevationScale
    elevationScale: CFG.hex3DElevScale, // max ≈ 250 km at tallest column
    colorRange:     getLutColorRange(def.lut, 6),
    coverage:       0.88,
    pickable:       false,   // picking inside HexagonLayer with 3D is costly; skip for now
    opacity:        0.90,
    updateTriggers: {
      getElevationWeight: [layerKey],
      getColorWeight:     [layerKey],
      colorRange:         [layerKey],
    },
  });
}

function getLutColorRange(lut, steps) {
  return Array.from({ length: steps }, (_, i) => {
    const li = Math.round((i / (steps - 1)) * 255) * 3;
    return [lut[li], lut[li + 1], lut[li + 2]];
  });
}

/* ── Camera transitions ─────────────────────────────────────── */

const EASE = t => t < 0.5 ? 2 * t * t : -1 + (4 - 2 * t) * t;

function enter3DView() {
  map.dragRotate.enable();
  map.touchZoomRotate.enableRotation();
  hideTooltip();
  map.easeTo({
    pitch:    CFG.hex3DPitch,
    bearing:  CFG.hex3DBearing,
    zoom:     Math.max(CFG.minZoom, map.getZoom() + CFG.hex3DZoomDelta),
    duration: CFG.hex3DTransition,
    easing:   EASE,
  });
}

function exit3DView() {
  map.dragRotate.disable();
  map.touchZoomRotate.disableRotation();
  map.easeTo({
    pitch:    0,
    bearing:  0,
    zoom:     Math.min(map.getZoom() - CFG.hex3DZoomDelta, CFG.maxZoom),
    duration: CFG.hex3DTransition,
    easing:   EASE,
  });
}

function toggle3D() {
  is3D = !is3D;
  document.getElementById('btn-3d').classList.toggle('active', is3D);
  document.getElementById('hint-3d').classList.toggle('visible', is3D);
  if (is3D) {
    enter3DView();
    deckOverlay.setProps({ layers: [build3DLayer(activeLayerKey)] });
  } else {
    exit3DView();
    deckOverlay.setProps({ layers: [buildSoilLayer(activeLayerKey)] });
  }
}

function init3DButton() {
  document.getElementById('btn-3d').addEventListener('click', toggle3D);
}

function toggleData() {
  dataVisible = !dataVisible;
  document.getElementById('btn-data').classList.toggle('active', dataVisible);
  if (dataVisible) {
    const layer = is3D ? build3DLayer(activeLayerKey) : buildSoilLayer(activeLayerKey);
    deckOverlay.setProps({ layers: [layer] });
  } else {
    deckOverlay.setProps({ layers: [] });
  }
}

function initDataButton() {
  const btn = document.getElementById('btn-data');
  btn.classList.add('active');   // data on by default
  btn.addEventListener('click', toggleData);
}
