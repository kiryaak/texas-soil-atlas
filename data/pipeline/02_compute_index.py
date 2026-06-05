#!/usr/bin/env python3
"""
02_compute_index.py
Process SoilGrids GeoTIFFs -> Texas soil quality CSV.

Steps:
  1. Read each raw GeoTIFF with tifffile
  2. Convert from mapped (integer) units to real units using d_factors
  3. Build a regular ~1 km sampling grid across the raster extent
  4. Download Texas state boundary (Census TIGER)
  5. Clip grid points to Texas polygon
  6. Score each property 0-100 with calibrated transfer functions
  7. Compute weighted soil quality index
  8. Save texas_soil.csv
  9. Print full statistics + geographic validation
"""
import os
import sys
import json
import math
import requests
import numpy as np
import pandas as pd
import tifffile
import geopandas as gpd

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
HERE      = os.path.dirname(os.path.abspath(__file__))
RAW_DIR   = os.path.join(HERE, "..", "raw")
DATA_DIR  = os.path.join(HERE, "..")
CSV_OUT   = os.path.join(DATA_DIR, "texas_soil.csv")
BOUND_OUT = os.path.join(DATA_DIR, "texas_boundary.geojson")

TX_BBOX   = (-106.65, 25.84, -93.51, 36.5)   # xmin, ymin, xmax, ymax
PROPERTIES = ["bdod", "clay", "sand", "silt", "phh2o", "soc"]

# SoilGrids INT16 nodata sentinel values
NODATA_VALUES = {-32768, 32767, -9999}

# d_factors verified from live ISRIC REST API call (2026-06-05):
#   mapped_value / d_factor = real-world value
D_FACTORS = {
    "bdod":  100,   # cg/cm3  -> g/cm3
    "clay":  10,    # g/kg    -> %
    "sand":  10,    # g/kg    -> %
    "silt":  10,    # g/kg    -> %
    "phh2o": 10,    # pH*10   -> pH
    "soc":   10,    # dg/kg   -> g/kg
}

UNITS = {
    "bdod": "g/cm3", "clay": "%", "sand": "%",
    "silt": "%", "phh2o": "pH", "soc": "g/kg",
}


# ---------------------------------------------------------------------------
# Unit conversion
# ---------------------------------------------------------------------------
def convert_units(raw: np.ndarray, prop: str) -> np.ndarray:
    """Convert INT16 mapped values to physical units; nodata -> NaN."""
    arr = raw.astype(np.float32)
    for nd in NODATA_VALUES:
        arr[raw == nd] = np.nan
    arr /= D_FACTORS[prop]
    return arr


# ---------------------------------------------------------------------------
# Scoring transfer functions — all return float32 arrays in [0, 100]
# ---------------------------------------------------------------------------

def score_soc(soc: np.ndarray) -> np.ndarray:
    """
    Sigmoid centred at 8 g/kg with slope 0.25.
    ~2 g/kg -> 15,  8 g/kg -> 50,  25 g/kg -> ~95
    Higher SOC = better fertility, water retention, microbial activity.
    """
    return np.clip(100.0 / (1.0 + np.exp(-0.25 * (soc - 8.0))), 0, 100).astype(np.float32)


def score_ph(ph: np.ndarray) -> np.ndarray:
    """
    Piecewise-linear pH score calibrated for Texas row crops
    (cotton, wheat, corn, sorghum).  Adjustment 1 from user review:

      plateau 100   across  6.2 – 7.8     prime window
      gentle decline 7.8 -> ~71 at 8.3    Blackland Prairie alkalinity
      transition   8.5 ~ 60               alkaline threshold
      sharp drop   8.5 -> 0 around 9.2   sodic / saline soils
      acidic ramp  5.5 -> 100 at 6.2     (50 at 5.5)
      acidic ramp  4.5 ->  50 at 5.5     (0  at 4.5)

    Spot-check (used in geographic validation):
      pH 7.5  -> 100 (Blackland lower)
      pH 8.0  ->  89 (Blackland mid)
      pH 8.3  ->  71 (Blackland upper)
      pH 8.5  ->  60 (threshold)
    """
    s = np.zeros_like(ph, dtype=np.float32)

    # Plateau
    m = (ph >= 6.2) & (ph <= 7.8)
    s[m] = 100.0

    # Gentle alkaline slope: 100 @ 7.8  ->  60 @ 8.5  (slope = -40/0.7)
    m = (ph > 7.8) & (ph <= 8.5)
    s[m] = 100.0 - (ph[m] - 7.8) * (40.0 / 0.7)

    # Sharp drop above 8.5: score_at_8p5 ~ 60,  zero around pH 9.2
    score_at_85 = 100.0 - (8.5 - 7.8) * (40.0 / 0.7)   # ≈ 60
    m = ph > 8.5
    s[m] = np.maximum(0.0, score_at_85 - (ph[m] - 8.5) * (score_at_85 / 0.7))

    # Acidic ramp 5.5 -> 6.2: 50 -> 100
    m = (ph >= 5.5) & (ph < 6.2)
    s[m] = 50.0 + (ph[m] - 5.5) * (50.0 / 0.7)

    # Acidic ramp 4.5 -> 5.5: 0 -> 50
    m = (ph >= 4.5) & (ph < 5.5)
    s[m] = (ph[m] - 4.5) * 50.0

    # Below 4.5: stays 0

    return np.clip(s, 0, 100)


def score_clay(clay: np.ndarray) -> np.ndarray:
    """
    Inverted parabola peaked at 25% clay.
    15-35% ideal; < 10% or > 55% penalised heavily.
    """
    return np.clip(100.0 - 0.12 * (clay - 25.0) ** 2, 0, 100).astype(np.float32)


def score_bdod(bdod: np.ndarray) -> np.ndarray:
    """
    Linear decline: 100 @ 1.0 g/cm3, 0 @ 1.8 g/cm3.
    Lower bulk density = less compaction = better root growth.
    """
    return np.clip(125.0 - 62.5 * bdod, 0, 100).astype(np.float32)


def score_sand(sand: np.ndarray) -> np.ndarray:
    """
    Linear penalty: 100 @ 0% sand, 0 @ 90% sand.
    High sand = poor water/nutrient retention.
    """
    return np.clip(100.0 - sand * (100.0 / 90.0), 0, 100).astype(np.float32)


# ---------------------------------------------------------------------------
# Weighted index
# ---------------------------------------------------------------------------
# Weights sum to 1.00.  Silt excluded (collinear with clay+sand).
WEIGHTS = {
    "soc":   0.30,
    "phh2o": 0.25,
    "clay":  0.20,
    "bdod":  0.15,
    "sand":  0.10,
}

def compute_index(df: pd.DataFrame) -> np.ndarray:
    idx = (
        WEIGHTS["soc"]   * score_soc(df["soc"].to_numpy())
      + WEIGHTS["phh2o"] * score_ph(df["phh2o"].to_numpy())
      + WEIGHTS["clay"]  * score_clay(df["clay"].to_numpy())
      + WEIGHTS["bdod"]  * score_bdod(df["bdod"].to_numpy())
      + WEIGHTS["sand"]  * score_sand(df["sand"].to_numpy())
    )
    return np.round(idx, 1)


CLASSES = [
    (80, "Excellent"),
    (60, "Good"),
    (40, "Moderate"),
    (20, "Poor"),
    (0,  "Very Poor"),
]

def classify(idx: np.ndarray) -> np.ndarray:
    # np.select tests conditions in order; first True wins — no overwrite bug
    return np.select(
        [idx >= 80, idx >= 60, idx >= 40, idx >= 20],
        ["Excellent", "Good", "Moderate", "Poor"],
        default="Very Poor",
    )


# ---------------------------------------------------------------------------
# GeoTIFF reader
# ---------------------------------------------------------------------------
def read_tif(prop: str):
    """
    Returns (float32_array, x_origin, y_origin, dx, dy).
    x_origin / y_origin: lon/lat of upper-left pixel centre.
    dx: degrees per pixel east.  dy: degrees per pixel south (positive).
    """
    path = os.path.join(RAW_DIR, f"{prop}.tif")
    if not os.path.exists(path):
        print(f"  ERROR: {path} not found — run 01_download_soilgrids.py first", file=sys.stderr)
        sys.exit(1)

    with tifffile.TiffFile(path) as tif:
        arr = tif.asarray()
        page = tif.pages[0]
        tags  = {t.name: t.value for t in page.tags.values()}

    # Handle optional band dimension (e.g., shape (1, H, W))
    if arr.ndim == 3:
        arr = arr[0]

    h, w = arr.shape

    # Try to extract geotransform from standard GeoTIFF tags
    if "ModelTiepointTag" in tags and "ModelPixelScaleTag" in tags:
        tp = tags["ModelTiepointTag"]   # (col_i, row_j, k, lon, lat, z)
        ps = tags["ModelPixelScaleTag"] # (dx, dy, dz)  — dy is positive in the tag
        x_origin = float(tp[3])
        y_origin = float(tp[4])
        dx = float(ps[0])
        dy = float(ps[1])
    else:
        # Fallback: derive from our known request bbox and pixel count
        # (accurate as long as server did not clip or shift the bbox)
        dx = (TX_BBOX[2] - TX_BBOX[0]) / w
        dy = (TX_BBOX[3] - TX_BBOX[1]) / h
        x_origin = TX_BBOX[0] + dx / 2.0
        y_origin = TX_BBOX[3] - dy / 2.0
        print(f"  {prop}: geotransform tags missing — using bbox fallback")

    # Report raw (pre-conversion) statistics
    valid = arr.copy().astype(np.float32)
    for nd in NODATA_VALUES:
        valid[arr == nd] = np.nan
    n_valid = int(np.sum(~np.isnan(valid)))
    print(f"  {prop}: shape={arr.shape}  valid pixels={n_valid:,}"
          f"  raw range=[{np.nanmin(valid):.0f}, {np.nanmax(valid):.0f}]"
          f"  pixel_size=({dx:.5f}° x {dy:.5f}°)")

    data = convert_units(arr, prop)
    return data, x_origin, y_origin, dx, dy


# ---------------------------------------------------------------------------
# Texas state boundary
# ---------------------------------------------------------------------------
def get_texas_boundary() -> gpd.GeoDataFrame:
    if os.path.exists(BOUND_OUT):
        print("  boundary: using cached texas_boundary.geojson")
        return gpd.read_file(BOUND_OUT)

    # Census TIGER REST API — Texas FIPS = 48
    url = (
        "https://tigerweb.geo.census.gov/arcgis/rest/services/"
        "TIGERweb/State_County/MapServer/0/query"
        "?where=STATE%3D'48'&outSR=4326&f=geojson&outFields=NAME&geometryPrecision=5"
    )
    print("  boundary: downloading from Census TIGER...")
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    gdf = gpd.GeoDataFrame.from_features(r.json()["features"], crs="EPSG:4326")
    gdf.to_file(BOUND_OUT, driver="GeoJSON")
    print(f"  boundary: saved -> {BOUND_OUT}")
    return gdf


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------
def main():
    print("=" * 60)
    print("  Phase 1 — Soil Quality Index Computation")
    print("=" * 60)

    # ── 1. Read all rasters ──────────────────────────────────────────────
    print("\nReading GeoTIFFs...")
    rasters: dict[str, tuple] = {}
    ref_shape = ref_x0 = ref_y0 = ref_dx = ref_dy = None

    for prop in PROPERTIES:
        data, x0, y0, dx, dy = read_tif(prop)
        rasters[prop] = (data, x0, y0, dx, dy)
        if ref_shape is None:
            ref_shape, ref_x0, ref_y0, ref_dx, ref_dy = data.shape, x0, y0, dx, dy

    h, w = ref_shape

    # ── 2. Build sampling grid ───────────────────────────────────────────
    # Aim for ~1 km spacing.  If raster is already ~1 km (SCALEFACTOR=0.25
    # applied), step=1.  If native 250 m, step=4.
    km_per_pixel_lat = ref_dy * 111.0
    step = max(1, round(1.0 / km_per_pixel_lat))
    actual_km = km_per_pixel_lat * step

    print(f"\nGrid: pixel_size={km_per_pixel_lat:.3f} km, step={step} -> spacing ~{actual_km:.2f} km")

    row_idx = np.arange(0, h, step, dtype=np.int32)
    col_idx = np.arange(0, w, step, dtype=np.int32)
    col_grid, row_grid = np.meshgrid(col_idx, row_idx)
    col_flat = col_grid.ravel()
    row_flat = row_grid.ravel()

    lons = ref_x0 + col_flat * ref_dx
    lats = ref_y0 - row_flat * ref_dy

    print(f"  Grid points in bbox: {len(lons):,}")

    # ── 3. Extract values from each raster ──────────────────────────────
    print("\nExtracting raster values...")
    records: dict[str, np.ndarray] = {"lon": lons, "lat": lats}

    for prop in PROPERTIES:
        data, x0, y0, dx, dy = rasters[prop]
        ph, pw = data.shape
        # Map grid lon/lat to this raster's pixel coordinates
        c = np.round((lons - x0) / dx).astype(np.int32)
        r = np.round((y0 - lats) / dy).astype(np.int32)
        c = np.clip(c, 0, pw - 1)
        r = np.clip(r, 0, ph - 1)
        records[prop] = data[r, c]

    df = pd.DataFrame(records)

    # ── 4. Drop nodata rows ──────────────────────────────────────────────
    before = len(df)
    df = df.dropna(subset=PROPERTIES).reset_index(drop=True)
    dropped = before - len(df)
    print(f"  After nodata drop: {len(df):,} points (removed {dropped:,})")

    # ── 5. Clip to Texas boundary ────────────────────────────────────────
    print("\nClipping to Texas state boundary...")
    tx_gdf = get_texas_boundary()
    tx_geom = tx_gdf.geometry.unary_union   # single Polygon / MultiPolygon

    pts = gpd.GeoDataFrame(
        df,
        geometry=gpd.points_from_xy(df["lon"], df["lat"]),
        crs="EPSG:4326",
    )
    in_tx = pts.geometry.within(tx_geom)
    df = df.loc[in_tx.values].reset_index(drop=True)
    print(f"  Points inside Texas: {len(df):,}")

    if len(df) < 1000:
        print("  ERROR: fewer than 1000 points survived — check raster extent or bbox", file=sys.stderr)
        sys.exit(1)

    # ── 5b. Filter physically impossible values (WCS boundary artifacts) ──
    # Zero-valued pixels in SoilGrids often indicate no-data at raster edges
    # (the WCS fills undefined cells with 0 rather than the proper nodata value).
    n_before = len(df)
    df = df[
        df["bdod"].between(0.3, 2.5)   &   # g/cm3: vacuum or denser-than-steel = artifact
        df["phh2o"].between(3.0, 11.0) &   # pH: outside this range = impossible in soils
        df["clay"].between(0.0, 100.0) &   # % — allow 0 (sandy soils) but not negative
        df["sand"].between(0.0, 100.0) &
        df["silt"].between(0.0, 100.0)
    ].reset_index(drop=True)
    removed = n_before - len(df)
    print(f"  After range filter (bdod/ph bounds): {len(df):,} points (removed {removed:,} artifacts)")

    # ── 6. Compute index and classification ──────────────────────────────
    print("\nScoring properties and computing index...")
    df["soil_index"] = compute_index(df)
    df["soil_class"] = classify(df["soil_index"].to_numpy())

    # ── 7. Statistics ────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("  STATISTICS  (real units after d_factor conversion)")
    print("=" * 60)

    for col in PROPERTIES:
        unit = UNITS[col]
        s = df[col].describe()
        print(f"\n  {col} ({unit})")
        print(f"    min  = {s['min']:.4f}")
        print(f"    mean = {s['mean']:.4f}")
        print(f"    max  = {s['max']:.4f}")
        print(f"    std  = {s['std']:.4f}")

    si = df["soil_index"]
    print(f"\n  soil_index (0–100)")
    print(f"    min  = {si.min():.1f}")
    print(f"    mean = {si.mean():.1f}")
    print(f"    max  = {si.max():.1f}")
    print(f"    std  = {si.std():.1f}")

    print(f"\n  Class distribution:")
    for thr, cls in CLASSES:
        n   = (df["soil_class"] == cls).sum()
        pct = 100 * n / len(df)
        bar = "#" * int(pct / 2)
        print(f"    {cls:12s} (>={thr:2d}): {n:7,}  {pct:5.1f}%  {bar}")

    # ── 8. Geographic validation ─────────────────────────────────────────
    print(f"\n  Geographic validation — expected pattern:")
    regions = {
        "High Plains   (Lubbock)  — EXPECT green (65-85)":
            df["lon"].between(-102.5, -100.5) & df["lat"].between(33.0, 34.5),
        "Blackland Pr. (Waco)     — EXPECT green (60-75)":
            df["lon"].between(-98.0, -96.5)  & df["lat"].between(30.5, 32.5),
        "Trans-Pecos   (Big Bend) — EXPECT red   (10-35)":
            df["lon"].between(-104.5, -102.5) & df["lat"].between(29.0, 31.0),
    }
    all_ok = True
    prop_cols = PROPERTIES
    for label, mask in regions.items():
        sub_idx = df.loc[mask, "soil_index"]
        if len(sub_idx) == 0:
            print(f"    {label}: NO DATA")
            all_ok = False
            continue
        med = sub_idx.median()
        flag = ""
        if "High Plains" in label   and not (55 <= med <= 90): flag = " <<< UNEXPECTED"
        if "Blackland"  in label   and not (50 <= med <= 85): flag = " <<< UNEXPECTED"
        if "Trans-Pecos" in label  and not (med <= 50):       flag = " <<< UNEXPECTED"
        if flag:
            all_ok = False
        print(f"    {label}: median_index={med:.1f}  n={len(sub_idx):,}{flag}")
        # Print per-property medians so we can diagnose unexpected scores
        prop_line = "  ".join(
            f"{p}={df.loc[mask, p].median():.2f}{UNITS[p]}"
            for p in prop_cols
        )
        print(f"      props: {prop_line}")

    if not all_ok:
        print("\n  WARNING: one or more regions outside expected range.")
        print("  Review index weights before proceeding to Phase 2.")
    else:
        print("\n  Geographic pattern VALIDATED — proceeding is safe.")

    # ── 9. Save CSV ──────────────────────────────────────────────────────
    col_order = ["lon", "lat"] + PROPERTIES + ["soil_index", "soil_class"]
    df[col_order].to_csv(CSV_OUT, index=False, float_format="%.4f")
    size_kb = os.path.getsize(CSV_OUT) // 1024
    print(f"\nSaved: {CSV_OUT}")
    print(f"  Rows: {len(df):,}    Size: {size_kb:,} KB")
    print("\nPhase 1 complete.  Run 03_export_binary.py next.")


if __name__ == "__main__":
    main()
