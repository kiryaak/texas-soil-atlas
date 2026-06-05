#!/usr/bin/env python3
"""
03_export_binary.py
Convert texas_soil.csv -> texas_soil.bin (compact Float32 binary).

Binary layout (all little-endian):
  Bytes 0–7   : magic b"TXSOIL01"
  Bytes 8–11  : n_points (uint32)
  Bytes 12–15 : n_cols   (uint32)
  Bytes 16–19 : col_names_json_len (uint32)
  Bytes 20–(20+L-1) : JSON-encoded list of column name strings (UTF-8)
  Bytes (20+L)–end  : data as n_points * n_cols Float32 values, row-major

Numeric columns written:
  lon, lat, bdod, clay, sand, silt, phh2o, soc, soil_index, soil_class_id

soil_class mapped to integers:
  0=Very Poor  1=Poor  2=Moderate  3=Good  4=Excellent

The web app reads this directly into a Float32Array for Deck.gl.
"""
import os
import json
import struct
import numpy as np
import pandas as pd

HERE     = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..")
CSV_IN   = os.path.join(DATA_DIR, "texas_soil.csv")
BIN_OUT  = os.path.join(DATA_DIR, "texas_soil.bin")

MAGIC = b"TXSOIL01"

CLASS_ENC = {
    "Very Poor": 0,
    "Poor":      1,
    "Moderate":  2,
    "Good":      3,
    "Excellent": 4,
}

FLOAT_COLS = ["lon", "lat", "bdod", "clay", "sand", "silt", "phh2o", "soc", "soil_index"]


def main():
    print("=" * 55)
    print("  Phase 1 — Export Binary")
    print("=" * 55)

    if not os.path.exists(CSV_IN):
        print(f"  ERROR: {CSV_IN} not found — run 02_compute_index.py first")
        return

    df = pd.read_csv(CSV_IN)
    print(f"  Loaded {len(df):,} rows from CSV")

    # Encode soil_class as integer
    df["soil_class_id"] = (
        df["soil_class"].map(CLASS_ENC).fillna(0).astype(np.float32)
    )

    all_cols = FLOAT_COLS + ["soil_class_id"]
    data = df[all_cols].values.astype(np.float32)
    n_points, n_cols = data.shape

    names_json  = json.dumps(all_cols).encode("utf-8")
    names_len   = len(names_json)

    with open(BIN_OUT, "wb") as fh:
        fh.write(MAGIC)
        fh.write(struct.pack("<I", n_points))
        fh.write(struct.pack("<I", n_cols))
        fh.write(struct.pack("<I", names_len))
        fh.write(names_json)
        fh.write(data.tobytes())

    size = os.path.getsize(BIN_OUT)
    raw_bytes = n_points * n_cols * 4

    print(f"  Points  : {n_points:,}")
    print(f"  Columns : {n_cols}  {all_cols}")
    print(f"  Raw data: {raw_bytes / 1e6:.1f} MB")
    print(f"  File    : {size / 1e6:.1f} MB  -> {BIN_OUT}")
    print("\nBinary export complete.")


if __name__ == "__main__":
    main()
