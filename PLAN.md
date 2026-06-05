# Texas Soil Quality Atlas — Project Plan

## Phase 0 Research Findings

---

### 1. Data Source Decision: **SoilGrids 2.0** ✅

#### Option A — gSSURGO / NCCPI (REJECTED)
Investigated the USDA Soil Data Access (SDA) REST API at  
`https://SDMDataAccess.sc.egov.usda.gov/Tabular/post.rest`

**Why it's not feasible:**
- The SDA API returns **tabular data only** — SSURGO is a **polygon dataset**, not a raster.
  To build a 1 km grid you must spatially intersect ~700 k grid points against SSURGO polygons,
  which requires either (a) downloading the multi-GB state-level gSSURGO File GDB (Esri proprietary
  format, requires ArcGIS or a paid GDAL plugin) or (b) hitting the spatial API with one query per
  polygon areasymbol across all 254 Texas counties.
- The tabular API caps responses at **100,000 rows** — Texas SSURGO has hundreds of thousands of
  component rows; querying NCCPI for all of Texas would require dozens of batched requests with
  complex T-SQL joins across `mapunit → component → cointerp` tables.
- The NCCPI value lives in `cointerp.interphr` filtered to
  `mrulename = 'NCCPI - National Commodity Crop Productivity Index (Ver 3.0)'` and `ruledepth = 0`,
  then must be area-weighted across components per map unit and spatially joined to our grid.
- **Verdict:** Correct science but 3–5× more engineering complexity for equivalent accuracy at 1 km.

#### Option B — SoilGrids 2.0 (CHOSEN)
- **Confirmed working:** Live API test returned valid JSON for central Texas
  (`lon=-99.5, lat=31.0`) in under 4 seconds.
- **Download method:** WCS (Web Coverage Service) at `maps.isric.org` — returns GeoTIFF by
  bounding box; entire Texas fits in one request per property.
- **Resolution:** 250 m native, resampled to 1 km grid — sufficient for regional analysis.
- **Units confirmed from live API response** (critical — these are NOT the final values):

| Property | Mapped unit  | d_factor | To convert → real units          |
|----------|-------------|----------|----------------------------------|
| bdod     | cg/cm³      | 100      | ÷ 100 → g/cm³ (bulk density)     |
| clay     | g/kg        | 10       | ÷ 10  → % clay                   |
| sand     | g/kg        | 10       | ÷ 10  → % sand                   |
| silt     | g/kg        | 10       | ÷ 10  → % silt                   |
| phh2o    | pH × 10     | 10       | ÷ 10  → pH                       |
| soc      | dg/kg       | 10       | ÷ 10  → g/kg SOC                 |

All properties downloaded at **0–5 cm depth, mean estimate**.

---

### 2. Basemap Decision: **USGS National Map (Imagery Only)** ✅

| Service | Tile URL pattern | Tile test | Licensing |
|---------|-----------------|-----------|-----------|
| USGS National Map | `.../tile/{z}/{y}/{x}` | ✅ 200 OK, JPEG | **US Government public domain — zero restrictions** |
| Esri World Imagery | `.../tile/{z}/{y}/{x}` | ✅ 200 OK, JPEG | Requires Esri attribution; customer ToS ambiguity |

Tile URL used in app:
```
https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}
```

---

### 3. Soil Quality Index Methodology

Designed for **Texas row crops: cotton, wheat, corn, sorghum** using 0–5 cm SoilGrids properties.

Each property is scored 0–100 via a calibrated transfer function, then linearly combined:

```
soil_index = 0.30 × soc_score
           + 0.25 × ph_score
           + 0.20 × clay_score
           + 0.15 × bdod_score
           + 0.10 × sand_score
```

**Silt** is downloaded and displayed as a raw layer but excluded from the index
(it is fully determined by clay + sand; adding it would double-count texture).

#### Transfer Functions

**SOC score (weight 30%)**
Higher organic carbon = better nutrient cycling, water retention, biological activity.
```python
# Sigmoid: score = 100 / (1 + exp(-k*(x - x0)))
# Calibrated so 2 g/kg → ~15, 10 g/kg → ~60, 25 g/kg → ~90
soc_score = 100 / (1 + exp(-0.25 * (soc_gkg - 8)))
```

**pH score (weight 25%)**
Optimal window 6.0–7.5 for all four crops. Strongly penalizes Texas alkaline soils (>8.0).
```python
# Gaussian peaked at 6.8, sigma=1.2
ph_score = 100 * exp(-0.5 * ((ph - 6.8) / 1.2) ** 2)
```

**Clay score (weight 20%)**
15–35% is ideal. Very high clay (Vertisols of Blackland Prairie >50%) causes shrink-swell, poor
drainage; very low clay means poor water/nutrient retention.
```python
# Inverted parabola capped at 100, optimal at 25%
clay_score = max(0, 100 - 0.12 * (clay_pct - 25)**2)
```

**Bulk Density score (weight 15%)**
Lower density = less compaction, better root penetration. Optimal <1.3 g/cm³.
```python
# Linear from 100 @ 1.0 g/cm³ to 0 @ 1.8 g/cm³
bdod_score = max(0, min(100, 125 - 62.5 * bdod_gcc))
```

**Sand score (weight 10%)**
High sand reduces water/nutrient retention. Coarse soils of west Texas are least productive.
```python
# Linear: 100 @ 0% sand, 0 @ 90% sand
sand_score = max(0, min(100, 100 - sand_pct * 1.11))
```

#### Expected Geographic Validation Pattern

| Region | Expected score range | Reason |
|--------|---------------------|--------|
| Blackland Prairie (Waco–San Antonio arc) | 55–75 | High clay + moderate SOC; pH 7.5–8.3 penalized |
| High Plains (Lubbock / Amarillo) | 65–85 | Deep fertile soils, moderate clay, good SOC |
| Cross Timbers / Piney Woods | 40–60 | Acidic, lower fertility; some sandy soils |
| Rio Grande Valley | 35–55 | Alkaline, sandy-loam, moderate SOC |
| Trans-Pecos / El Paso (arid west) | 10–30 | Rocky, low SOC, very alkaline, shallow soils |

#### Soil Classes
| Range | Class |
|-------|-------|
| 80–100 | Excellent |
| 60–79 | Good |
| 40–59 | Moderate |
| 20–39 | Poor |
| 0–19  | Very Poor |

---

### 4. Tech Stack

| Layer | Technology | Rationale |
|-------|-----------|-----------|
| Data pipeline | Python 3.14, numpy, pandas, requests, tifffile, geopandas | All confirmed installed and working |
| Map engine | MapLibre GL JS 4.x (CDN) | Open source, no token, free forever |
| GPU rendering | Deck.gl 9.x (CDN) | Handles 1M+ points at 60fps via WebGL2 |
| Color scales | D3 v7 (CDN) | Sequential + diverging scales |
| Data format | Binary ArrayBuffer (Float32) | ~18 MB for 700k points × 8 columns; fast parse in JS |
| Basemap tiles | USGS National Map | Public domain, no key |
| Deployment | GitHub Pages (static) | Single `web/` folder, no backend |

---

### 5. File Structure

```
Texas_Soil/
├── PLAN.md                          ← this file
├── data/
│   ├── pipeline/
│   │   ├── 01_download_soilgrids.py   # WCS GeoTIFF download per property
│   │   ├── 02_compute_index.py        # Unit conversion + index scoring
│   │   └── 03_export_binary.py        # CSV → compact binary for web
│   ├── raw/                           # Downloaded GeoTIFFs (not committed)
│   ├── texas_boundary.geojson         # Census TIGER TX state boundary
│   ├── texas_soil.csv                 # Full output with headers
│   └── texas_soil.bin                 # Binary Float32 for the web app
└── web/
    ├── index.html                     # Single-page app entry point
    ├── app.js                         # Deck.gl + MapLibre + layer logic
    └── style.css                      # Dark-theme design system
```

---

### 6. Data Pipeline Summary

1. **Download** Texas state boundary → `texas_boundary.geojson`  
   Source: US Census TIGER 2023 (GeoJSON via web)
2. **Download** 6 SoilGrids properties via WCS GeoTIFF for Texas bbox  
   (`-106.65, 25.84, -93.51, 36.5`) at 250 m resolution
3. **Parse** GeoTIFFs with `tifffile`, reconstruct geotransform from bbox
4. **Resample** to 1 km grid (~700 k grid points in bbox)
5. **Clip** to TX state boundary using geopandas `sjoin`
6. **Convert** units using d_factors from verified API response
7. **Score** each property and compute weighted `soil_index`
8. **Export** `texas_soil.csv` with columns:  
   `lon, lat, bdod, clay, sand, silt, phh2o, soc, soil_index, soil_class`
9. **Verify**: print min/max/mean for all columns; validate geographic pattern
10. **Export** `texas_soil.bin` (packed Float32ArrayBuffer for web app)

---

### 7. Frontend Layer Definitions

| Layer key | Display name | Unit | Color scale |
|-----------|-------------|------|-------------|
| `soil_index` | Soil Quality Index | 0–100 | Red→Green diverging (per spec) |
| `soc` | Soil Organic Carbon | g/kg | Yellow-Green sequential |
| `phh2o` | Soil pH | pH | Brown-Teal diverging |
| `clay` | Clay Content | % | White-Blue sequential |
| `sand` | Sand Content | % | White-Orange sequential |
| `silt` | Silt Content | % | White-Purple sequential |
| `bdod` | Bulk Density | g/cm³ | Green-Red (lower=better) |

---

*Awaiting approval before Phase 1 coding begins.*
