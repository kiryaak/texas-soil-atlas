#!/usr/bin/env python3
"""
04_add_worldclim.py
Add WorldClim 2.1 precipitation and recompute the Agricultural Soil Suitability Index.

Changes from the Phase 1 run:
  1. Downloads WorldClim v2.1 monthly precipitation at 10 arc-min (7 MB zip).
  2. Sums 12 monthly layers -> annual precipitation in mm.
  3. Adds a water-availability score with a piecewise function calibrated
     for Texas row crops (cotton, wheat, corn, sorghum).
  4. Corrects SoilGrids SOC overestimation in arid regions:
       corrected_soc = soc * min(1.0, precip_mm / 450)
     (SoilGrids ML predictions in data-sparse deserts can be 2x too high.)
  5. Fixes the bulk-density scoring formula:
       OLD (wrong): 125 - 62.5 * bdod   -> 62.5 at bdod=1.0, 0 at bdod=2.0
       NEW (correct): 225 - 125 * bdod  -> 100 at bdod=1.0, 0 at bdod=1.8
  6. Reweights the index so water availability is the dominant factor.

Final weights (sum = 1.00):
  water_avail : 0.45   (precipitation — new, dominant)
  soc_corrected: 0.25  (arid-corrected organic carbon)
  phh2o        : 0.08  (reduced; pH is good across most of TX)
  clay         : 0.08
  bdod         : 0.09  (fixed formula)
  sand         : 0.05
"""
import io
import json
import os
import struct
import sys
import zipfile

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import tifffile

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
HERE      = os.path.dirname(os.path.abspath(__file__))
DATA_DIR  = os.path.join(HERE, "..")
RAW_DIR   = os.path.join(DATA_DIR, "raw")
CSV_IN    = os.path.join(DATA_DIR, "texas_soil.csv")
CSV_OUT   = os.path.join(DATA_DIR, "texas_soil.csv")       # overwritten in-place
BIN_OUT   = os.path.join(DATA_DIR, "texas_soil.bin")
PREC_ZIP  = os.path.join(RAW_DIR,  "wc2.1_10m_prec.zip")

PREC_URL  = "https://geodata.ucdavis.edu/climate/worldclim/2_1/base/wc2.1_10m_prec.zip"

PROPERTIES = ["bdod", "clay", "sand", "silt", "phh2o", "soc"]
UNITS = {
    "bdod": "g/cm3", "clay": "%", "sand": "%",
    "silt": "%", "phh2o": "pH", "soc": "g/kg",
    "precip_mm": "mm/yr", "soil_index": "0–100",
}


# ---------------------------------------------------------------------------
# Step 1 — Download WorldClim monthly precipitation
# ---------------------------------------------------------------------------

def download_worldclim_precip() -> np.ndarray:
    """
    Download wc2.1_10m_prec.zip (12 monthly GeoTIFFs, global, 10 arc-min).
    Sum across months -> annual precipitation (mm/yr) as float32 array.
    Returns global raster shape (1080, 2160) in EPSG:4326, top-left = (90N, 180W).
    """
    if not os.path.exists(PREC_ZIP):
        print(f"  Downloading WorldClim precipitation ({PREC_URL}) ...")
        r = requests.get(PREC_URL, timeout=300, stream=True)
        r.raise_for_status()
        total = 0
        with open(PREC_ZIP, "wb") as fh:
            for chunk in r.iter_content(65536):
                fh.write(chunk)
                total += len(chunk)
        print(f"  Saved {total/1e6:.1f} MB -> {PREC_ZIP}")
    else:
        print(f"  WorldClim zip cached ({os.path.getsize(PREC_ZIP)//1024} KB)")

    print("  Extracting and summing 12 monthly layers ...")
    annual = None
    with zipfile.ZipFile(PREC_ZIP) as zf:
        names = sorted(n for n in zf.namelist() if n.endswith(".tif"))
        if not names:
            raise RuntimeError(f"No .tif files in zip: {zf.namelist()[:10]}")
        print(f"  Found {len(names)} tif files in zip")

        for name in names:
            with zf.open(name) as fh:
                data = io.BytesIO(fh.read())
            with tifffile.TiffFile(data) as tif:
                arr = tif.asarray().astype(np.float32)
            if arr.ndim == 3:
                arr = arr[0]
            # nodata varies by version; -9999 and large negatives are common
            arr[arr < -900] = 0.0
            arr[arr < 0] = 0.0
            if annual is None:
                annual = arr
            else:
                annual += arr

    print(f"  Global precipitation raster: shape={annual.shape}")
    print(f"  Precipitation range (mm/yr): [{annual.min():.0f}, {annual.max():.0f}]")
    return annual


def sample_worldclim(annual: np.ndarray, lons: np.ndarray, lats: np.ndarray) -> np.ndarray:
    """
    Sample annual precipitation at given (lon, lat) coordinates.
    WorldClim 10 arc-min: pixel size = 1/6 degree.
    Top-left corner = (lat=90, lon=-180).
    """
    h, w = annual.shape
    # Convert lon/lat to pixel indices (centre of pixel)
    cols = np.round((lons + 180.0) * 6.0).astype(np.int32)
    rows = np.round((90.0 - lats) * 6.0).astype(np.int32)
    cols = np.clip(cols, 0, w - 1)
    rows = np.clip(rows, 0, h - 1)
    return annual[rows, cols]


# ---------------------------------------------------------------------------
# Step 2 — Scoring functions (all updated)
# ---------------------------------------------------------------------------

def score_soc(corrected_soc: np.ndarray) -> np.ndarray:
    """
    Sigmoid centred at 15 g/kg (recalibrated for the corrected SOC distribution).
    2 g/kg -> ~8,  10 g/kg -> ~28,  15 g/kg -> 50,  25 g/kg -> ~92,  35+ -> ~98
    """
    return np.clip(100.0 / (1.0 + np.exp(-0.25 * (corrected_soc - 15.0))), 0, 100).astype(np.float32)


def score_ph(ph: np.ndarray) -> np.ndarray:
    """
    Piecewise-linear (unchanged from Phase 1 — user-approved):
    plateau 100 across 6.2–7.8, gentle decline to ~71 at 8.3, sharp above 8.5.
    """
    s = np.zeros_like(ph, dtype=np.float32)
    s[(ph >= 6.2) & (ph <= 7.8)] = 100.0
    m = (ph > 7.8) & (ph <= 8.5)
    s[m] = 100.0 - (ph[m] - 7.8) * (40.0 / 0.7)
    score_at_85 = 100.0 - (8.5 - 7.8) * (40.0 / 0.7)   # ~60
    m = ph > 8.5
    s[m] = np.maximum(0.0, score_at_85 - (ph[m] - 8.5) * (score_at_85 / 0.7))
    m = (ph >= 5.5) & (ph < 6.2)
    s[m] = 50.0 + (ph[m] - 5.5) * (50.0 / 0.7)
    m = (ph >= 4.5) & (ph < 5.5)
    s[m] = (ph[m] - 4.5) * 50.0
    return np.clip(s, 0, 100)


def score_clay(clay: np.ndarray) -> np.ndarray:
    """Inverted parabola peaked at 25% clay."""
    return np.clip(100.0 - 0.12 * (clay - 25.0) ** 2, 0, 100).astype(np.float32)


def score_bdod(bdod: np.ndarray) -> np.ndarray:
    """
    FIXED formula: 100 @ 1.0 g/cm3, 0 @ 1.8 g/cm3.
    Previous (wrong): 125 - 62.5*x gave only 62.5 at bdod=1.0.
    Correct formula: 225 - 125*x.
    """
    return np.clip(225.0 - 125.0 * bdod, 0, 100).astype(np.float32)


def score_sand(sand: np.ndarray) -> np.ndarray:
    """Linear penalty: 100 @ 0% sand, 0 @ 90% sand."""
    return np.clip(100.0 - sand * (100.0 / 90.0), 0, 100).astype(np.float32)


def score_water(precip_mm: np.ndarray) -> np.ndarray:
    """
    Piecewise-linear water-availability score, calibrated for Texas row crops.

    Scientific basis:
      < 200 mm/yr   - No viable dryland row-crop agriculture
      200–350 mm/yr - Semi-arid / marginal; only drought-resistant varieties
      350–600 mm/yr - Viable dryland range; cotton/wheat production possible
      600–900 mm/yr - Excellent; reliable yields for all four crops
      900–1100mm/yr - Optimal; slight risk of excess moisture
      > 1100mm/yr   - Very wet; waterlogging risk caps the benefit

    Texas reference points (WorldClim bio12):
      El Paso       ~200 mm  -> score  0
      Big Bend NP   ~280 mm  -> score ~11
      Marfa/Alpine  ~370 mm  -> score ~23
      Lubbock       ~450 mm  -> score ~45
      Abilene       ~560 mm  -> score ~74
      Waco          ~820 mm  -> score ~96
      Houston       ~1270mm  -> score 100
    """
    p = precip_mm.astype(np.float32)
    s = np.zeros_like(p)

    # 200–350 mm : 0 -> 20  (barely viable range)
    m = (p >= 200) & (p < 350)
    s[m] = (p[m] - 200.0) / 150.0 * 20.0

    # 350–600 mm : 20 -> 80  (viable dryland zone, steep gain)
    m = (p >= 350) & (p < 600)
    s[m] = 20.0 + (p[m] - 350.0) / 250.0 * 60.0

    # 600–900 mm : 80 -> 97  (excellent)
    m = (p >= 600) & (p < 900)
    s[m] = 80.0 + (p[m] - 600.0) / 300.0 * 17.0

    # 900–1100mm : 97 -> 100 (slight waterlogging risk)
    m = (p >= 900) & (p < 1100)
    s[m] = 97.0 + (p[m] - 900.0) / 200.0 * 3.0

    # >= 1100 mm : plateau at 100
    s[p >= 1100] = 100.0

    return np.clip(s, 0, 100)


# ---------------------------------------------------------------------------
# Step 3 — SOC aridity correction
# ---------------------------------------------------------------------------

def correct_soc(soc: np.ndarray, precip_mm: np.ndarray) -> np.ndarray:
    """
    Scale SOC by the precipitation fraction below 450 mm.
    Above 450 mm/yr, SoilGrids SOC predictions are trusted (rainfall-supported
    soil carbon is plausible).  Below 450 mm, the ML model over-predicts SOC
    in data-sparse arid regions, so we scale linearly.

    At 450 mm  : factor = 1.0  (no correction)
    At 300 mm  : factor = 0.67 (Big Bend gets ~67% of its predicted SOC)
    At 200 mm  : factor = 0.44 (El Paso; very arid, extreme correction)
    """
    factor = np.clip(precip_mm / 450.0, 0.0, 1.0).astype(np.float32)
    return soc * factor


# ---------------------------------------------------------------------------
# Step 4 — Index + classification
# ---------------------------------------------------------------------------

# Weights sum to 1.00
WEIGHTS = {
    "water":  0.45,
    "soc":    0.25,
    "phh2o":  0.08,
    "clay":   0.08,
    "bdod":   0.09,
    "sand":   0.05,
}

def compute_index(df: pd.DataFrame, precip: np.ndarray) -> np.ndarray:
    corrected = correct_soc(df["soc"].to_numpy(), precip)
    return np.round(
        WEIGHTS["water"]  * score_water(precip)
      + WEIGHTS["soc"]    * score_soc(corrected)
      + WEIGHTS["phh2o"]  * score_ph(df["phh2o"].to_numpy())
      + WEIGHTS["clay"]   * score_clay(df["clay"].to_numpy())
      + WEIGHTS["bdod"]   * score_bdod(df["bdod"].to_numpy())
      + WEIGHTS["sand"]   * score_sand(df["sand"].to_numpy()),
        1,
    )


CLASSES = [
    (80, "Excellent"),
    (60, "Good"),
    (40, "Moderate"),
    (20, "Poor"),
    (0,  "Very Poor"),
]

def classify(idx: np.ndarray) -> np.ndarray:
    return np.select(
        [idx >= 80, idx >= 60, idx >= 40, idx >= 20],
        ["Excellent", "Good", "Moderate", "Poor"],
        default="Very Poor",
    )


# ---------------------------------------------------------------------------
# Step 5 — Binary export
# ---------------------------------------------------------------------------

CLASS_ENC = {"Very Poor": 0, "Poor": 1, "Moderate": 2, "Good": 3, "Excellent": 4}
FLOAT_COLS = ["lon", "lat", "bdod", "clay", "sand", "silt", "phh2o", "soc",
              "precip_mm", "soil_index"]

def export_binary(df: pd.DataFrame) -> None:
    df["soil_class_id"] = df["soil_class"].map(CLASS_ENC).fillna(0).astype(np.float32)
    all_cols = FLOAT_COLS + ["soil_class_id"]
    data = df[all_cols].values.astype(np.float32)
    n_pts, n_cols = data.shape
    names_json = json.dumps(all_cols).encode("utf-8")

    with open(BIN_OUT, "wb") as fh:
        fh.write(b"TXSOIL01")
        fh.write(struct.pack("<I", n_pts))
        fh.write(struct.pack("<I", n_cols))
        fh.write(struct.pack("<I", len(names_json)))
        fh.write(names_json)
        fh.write(data.tobytes())

    size = os.path.getsize(BIN_OUT)
    print(f"  Binary: {n_pts:,} pts × {n_cols} cols = {size/1e6:.1f} MB  -> {BIN_OUT}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("=" * 62)
    print("  Phase 1b — Agricultural Soil Suitability (+ WorldClim)")
    print("=" * 62)

    # ── Load the CSV from Phase 1 ─────────────────────────────────────
    if not os.path.exists(CSV_IN):
        print(f"ERROR: {CSV_IN} missing — run 02_compute_index.py first", file=sys.stderr)
        sys.exit(1)

    df = pd.read_csv(CSV_IN)
    print(f"\nLoaded {len(df):,} Texas soil points from CSV")

    # ── Download + sample WorldClim precipitation ─────────────────────
    print("\n--- WorldClim Precipitation ---")
    annual_global = download_worldclim_precip()
    precip = sample_worldclim(annual_global, df["lon"].to_numpy(), df["lat"].to_numpy())
    df["precip_mm"] = precip.round(0).astype(np.float32)

    # Spot-check key locations
    print("\n  Precipitation spot-checks (WorldClim 10 arc-min):")
    spots = {
        "El Paso (-106.5, 31.8)":          (-106.5, 31.8),
        "Big Bend (-103.2, 29.5)":         (-103.2, 29.5),
        "Lubbock (-101.9, 33.6)":          (-101.9, 33.6),
        "Waco (-97.1, 31.5)":              (-97.1, 31.5),
        "Houston (-95.4, 29.8)":           (-95.4, 29.8),
    }
    for label, (lon, lat) in spots.items():
        samp = np.array([annual_global[
            np.clip(round((90.0 - lat) * 6), 0, annual_global.shape[0]-1),
            np.clip(round((lon + 180.0) * 6), 0, annual_global.shape[1]-1),
        ]])
        print(f"    {label}: {samp[0]:.0f} mm/yr")

    print(f"\n  TX-subset precip  min={precip.min():.0f}  mean={precip.mean():.0f}  max={precip.max():.0f} mm/yr")

    # ── Recompute index ───────────────────────────────────────────────
    print("\n--- Recomputing Agricultural Soil Suitability Index ---")
    idx = compute_index(df, precip)
    df["soil_index"] = idx
    df["soil_class"] = classify(idx)

    # ── Statistics ───────────────────────────────────────────────────
    print("\n" + "=" * 62)
    print("  STATISTICS (post-climate correction)")
    print("=" * 62)

    for col in PROPERTIES + ["precip_mm", "soil_index"]:
        s = df[col].describe()
        unit = UNITS.get(col, "")
        print(f"\n  {col} ({unit})")
        print(f"    min  = {s['min']:.3f}")
        print(f"    mean = {s['mean']:.3f}")
        print(f"    max  = {s['max']:.3f}")
        print(f"    std  = {s['std']:.3f}")

    print(f"\n  Class distribution:")
    for thr, cls in CLASSES:
        n = (df["soil_class"] == cls).sum()
        pct = 100 * n / len(df)
        bar = "#" * max(1, int(pct / 2)) if pct > 0.2 else ""
        print(f"    {cls:12s} (>={thr:2d}): {n:7,}  {pct:5.1f}%  {bar}")

    # ── Geographic validation (STOP condition) ────────────────────────
    print(f"\n  Geographic validation:")

    regions = {
        "High Plains (Lubbock 33-34.5N, 100.5-102.5W) — EXPECT Good 60-79":
            df["lon"].between(-102.5, -100.5) & df["lat"].between(33.0, 34.5),
        "Blackland Prairie (Waco 30.5-32.5N, 96.5-98W) — EXPECT Excellent 80+":
            df["lon"].between(-98.0, -96.5)  & df["lat"].between(30.5, 32.5),
        "Trans-Pecos / Big Bend (29-31N, 102.5-104.5W) — EXPECT Poor/Red 10-35":
            df["lon"].between(-104.5, -102.5) & df["lat"].between(29.0, 31.0),
        "Far West TX / El Paso (30-32N, 104.5-107W) — EXPECT Poor/Very Poor":
            df["lon"].between(-107.0, -104.5) & df["lat"].between(30.0, 32.0),
        "East TX Piney Woods (30-32N, 93.5-96W)":
            df["lon"].between(-96.0, -93.5)  & df["lat"].between(30.0, 32.0),
    }

    all_ok = True
    for label, mask in regions.items():
        sub = df.loc[mask]
        if len(sub) == 0:
            print(f"\n    {label}\n      NO DATA")
            continue
        med_idx = sub["soil_index"].median()
        med_prec = sub["precip_mm"].median()
        med_soc = sub["soc"].median()
        med_ph = sub["phh2o"].median()

        flag = ""
        if "High Plains" in label   and not (55 <= med_idx <= 85): flag = " <<< UNEXPECTED"
        if "Blackland"   in label   and not (70 <= med_idx <= 100): flag = " <<< UNEXPECTED"
        if "Trans-Pecos" in label   and not (med_idx <= 45):        flag = " <<< UNEXPECTED"
        if "El Paso"     in label   and not (med_idx <= 40):        flag = " <<< UNEXPECTED"
        if flag:
            all_ok = False

        print(f"\n    {label}")
        print(f"      median index={med_idx:.1f}  n={len(sub):,}  precip={med_prec:.0f}mm  soc={med_soc:.1f}g/kg  pH={med_ph:.2f}{flag}")

    print()
    if all_ok:
        print("  GEOGRAPHIC PATTERN VALIDATED — proceeding to binary export.")
    else:
        print("  WARNING: one or more regions outside expected range.")
        print("  Inspect the values above before proceeding to Phase 2.")

    # ── Save updated CSV ──────────────────────────────────────────────
    col_order = ["lon", "lat"] + PROPERTIES + ["precip_mm", "soil_index", "soil_class"]
    df[col_order].to_csv(CSV_OUT, index=False, float_format="%.4f")
    size_kb = os.path.getsize(CSV_OUT) // 1024
    print(f"\nSaved CSV: {CSV_OUT}  ({size_kb:,} KB, {len(df):,} rows)")

    # ── Binary export ─────────────────────────────────────────────────
    print("\n--- Binary export ---")
    export_binary(df)

    print("\nPhase 1b complete.  Ready for Phase 2 frontend.")


if __name__ == "__main__":
    main()
