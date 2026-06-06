/* ─────────────────────────────────────────────────────────────
   Texas Soil Atlas — app.js
   Step 1: Basemap · Texas mask · Border · Camera lock
   ───────────────────────────────────────────────────────────── */

const CFG = {
  center:    [-99.5, 31.0],
  zoom:       5.8,
  minZoom:    5.5,
  // USDA NAIP is 1m native resolution → zoom 15 is crisp, zoom 16+ upscales.
  maxZoom:   15,
  // Loose enough that the TX border never clips at map edge
  maxBounds: [[-109.0, 23.5], [-91.0, 38.5]],

  // USDA NAIP via USDA-APFO ArcGIS service — public domain, no key required.
  // Sharper than USGS National Map at zoom 13–15 (tested against both).
  basemapTiles: [
    'https://gis.apfo.usda.gov/arcgis/rest/services/NAIP/USDA_CONUS_PRIME/ImageServer/tile/{z}/{y}/{x}',
  ],
  boundaryPath: '../data/texas_boundary.geojson',

  maskColor:   '#080A0D',
  maskOpacity: 0.84,

  borderColor: 'rgba(155, 200, 255, 0.78)',
  borderWidth: 1.5,
  borderBlur:  0.4,
};

/* ─── Loading veil ──────────────────────────────────────────── */
const veil = document.createElement('div');
veil.id = 'loading-veil';
veil.innerHTML = `
  <div class="loading-label">Loading basemap…</div>
  <div class="loading-bar"></div>
`;
document.body.appendChild(veil);

function hideVeil() {
  veil.classList.add('fade-out');
  setTimeout(() => veil.remove(), 500);
}

/* ─── Map initialisation ────────────────────────────────────── */
// Exposed for screenshot/debug tooling only
window._map = null;

const map = new maplibregl.Map({
  container: 'map',
  style: buildBaseStyle(),
  center:    CFG.center,
  zoom:      CFG.zoom,
  minZoom:   CFG.minZoom,
  maxZoom:   CFG.maxZoom,
  maxBounds: CFG.maxBounds,
  pitchWithRotate: true,   // needed for Step 3 3D mode
  dragRotate: false,       // off until 3D mode
  attributionControl: false,
  hash: false,
});

function buildBaseStyle() {
  return {
    version: 8,
    glyphs: 'https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf',
    sources: {
      usgs: {
        type: 'raster',
        tiles: CFG.basemapTiles,
        tileSize: 256,
        maxzoom: 16,
      },
    },
    layers: [
      {
        id:   'usgs-satellite',
        type: 'raster',
        source: 'usgs',
        paint: { 'raster-opacity': 1.0 },
      },
    ],
  };
}

/* ─── On map load ───────────────────────────────────────────── */
window._map = map;

map.on('load', async () => {
  try {
    const boundary = await loadBoundary();
    addMask(boundary);
    addBorder(boundary);
    setupHUD();
    hideVeil();
  } catch (err) {
    console.error('Failed to load boundary:', err);
    hideVeil();
  }
});

/* ─── Load Texas boundary ───────────────────────────────────── */
async function loadBoundary() {
  const resp = await fetch(CFG.boundaryPath);
  if (!resp.ok) throw new Error(`HTTP ${resp.status} fetching boundary`);
  return resp.json();
}

/* ─── Inverse-mask polygon (world minus Texas) ──────────────── */
function buildInverseMask(geojson) {
  // World exterior ring — counterclockwise (GeoJSON convention for outer ring)
  const worldRing = [
    [-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90],
  ];

  const geom = geojson.features[0].geometry;
  let sourceRings = [];

  if (geom.type === 'Polygon') {
    sourceRings = geom.coordinates;
  } else if (geom.type === 'MultiPolygon') {
    // Flatten all polygons — take every ring
    for (const poly of geom.coordinates) {
      sourceRings = sourceRings.concat(poly);
    }
  }

  // Reverse Texas rings so they wind clockwise → treated as holes in the world polygon
  const holeRings = sourceRings.map(ring => [...ring].reverse());

  return {
    type: 'Feature',
    geometry: {
      type: 'Polygon',
      coordinates: [worldRing, ...holeRings],
    },
    properties: {},
  };
}

function addMask(boundary) {
  const maskFeature = buildInverseMask(boundary);

  map.addSource('texas-mask-src', {
    type: 'geojson',
    data: { type: 'FeatureCollection', features: [maskFeature] },
  });

  map.addLayer({
    id:     'texas-mask',
    type:   'fill',
    source: 'texas-mask-src',
    paint: {
      'fill-color':   CFG.maskColor,
      'fill-opacity': CFG.maskOpacity,
    },
  });
}

/* ─── Texas border line ─────────────────────────────────────── */
function addBorder(boundary) {
  map.addSource('texas-boundary-src', {
    type: 'geojson',
    data: boundary,
  });

  // Soft glow pass (wider, very faint)
  map.addLayer({
    id:     'texas-border-glow',
    type:   'line',
    source: 'texas-boundary-src',
    paint: {
      'line-color':   CFG.borderColor,
      'line-width':   4,
      'line-blur':    4,
      'line-opacity': 0.22,
    },
  });

  // Crisp border line on top
  map.addLayer({
    id:     'texas-border',
    type:   'line',
    source: 'texas-boundary-src',
    paint: {
      'line-color':   CFG.borderColor,
      'line-width':   CFG.borderWidth,
      'line-blur':    CFG.borderBlur,
      'line-opacity': 1.0,
    },
  });
}

/* ─── Coordinate HUD ────────────────────────────────────────── */
function setupHUD() {
  const lonEl  = document.getElementById('hud-lon');
  const latEl  = document.getElementById('hud-lat');
  const zoomEl = document.getElementById('hud-zoom');

  function updateZoom() {
    zoomEl.textContent = map.getZoom().toFixed(2);
  }

  map.on('mousemove', e => {
    const { lng, lat } = e.lngLat;
    lonEl.textContent  = formatCoord(lng, 'lon');
    latEl.textContent  = formatCoord(lat, 'lat');
    lonEl.classList.add('active');
    latEl.classList.add('active');
  });

  map.on('mouseleave', () => {
    lonEl.textContent = '—';
    latEl.textContent = '—';
    lonEl.classList.remove('active');
    latEl.classList.remove('active');
  });

  map.on('zoom', updateZoom);
  map.on('zoomend', updateZoom);
  updateZoom();
}

function formatCoord(val, axis) {
  const abs  = Math.abs(val).toFixed(4);
  const sign = val < 0 ? '−' : '+';
  const pad  = axis === 'lon' ? abs.padStart(8, '0') : abs.padStart(7, '0');
  return `${sign}${pad}`;
}
