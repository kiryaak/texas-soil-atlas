#!/usr/bin/env python3
"""
01_download_soilgrids.py
Download SoilGrids 2.0 WCS GeoTIFF data for Texas at ~1 km resolution.

Unit conversions verified from live ISRIC REST API (2026-06-05):
  bdod : cg/cm3   d_factor=100  -> /100 -> g/cm3  (bulk density)
  clay : g/kg     d_factor=10   -> /10  -> %       (clay fraction)
  sand : g/kg     d_factor=10   -> /10  -> %       (sand fraction)
  silt : g/kg     d_factor=10   -> /10  -> %       (silt fraction)
  phh2o: pH*10    d_factor=10   -> /10  -> pH      (water pH)
  soc  : dg/kg    d_factor=10   -> /10  -> g/kg    (organic carbon)
"""
import os
import sys
import time
import requests

# Texas bounding box: lon_min, lat_min, lon_max, lat_max
TX_BBOX = (-106.65, 25.84, -93.51, 36.5)

PROPERTIES = ["bdod", "clay", "sand", "silt", "phh2o", "soc"]

RAW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "raw")


def build_url(prop: str, use_scale: bool = True) -> str:
    xmin, ymin, xmax, ymax = TX_BBOX
    parts = [
        f"https://maps.isric.org/mapserv?map=/map/{prop}.map",
        "SERVICE=WCS",
        "VERSION=2.0.1",
        "REQUEST=GetCoverage",
        f"COVERAGEID={prop}_0-5cm_mean",
        "FORMAT=GEOTIFF_INT16",
        # SoilGrids WCS treats X=lon, Y=lat (non-standard convention confirmed by ISRIC)
        f"SUBSET=X({xmin},{xmax})",
        f"SUBSET=Y({ymin},{ymax})",
        "SUBSETTINGCRS=http://www.opengis.net/def/crs/EPSG/0/4326",
        "OUTPUTCRS=http://www.opengis.net/def/crs/EPSG/0/4326",
    ]
    if use_scale:
        # Request at ~1 km (native is 250 m, factor 0.25 reduces to 1 km)
        parts.append("SCALEFACTOR=0.25")
    url = parts[0] + "&" + "&".join(parts[1:])
    return url


def download_property(prop: str) -> str:
    """Download one property GeoTIFF.  Returns path to saved file."""
    os.makedirs(RAW_DIR, exist_ok=True)
    out_path = os.path.join(RAW_DIR, f"{prop}.tif")

    if os.path.exists(out_path) and os.path.getsize(out_path) > 50_000:
        size_kb = os.path.getsize(out_path) // 1024
        print(f"  {prop}: already exists ({size_kb} KB) — skipping")
        return out_path

    # Try scaled first (smaller download), then full resolution as fallback
    for attempt, use_scale in enumerate([(True, "scaled 1 km"), (False, "full 250 m")]):
        scale_flag, label = use_scale, ["scaled 1 km", "full 250 m"][attempt]
        url = build_url(prop, scale_flag)

        print(f"  {prop}: attempting {label}...")

        try:
            resp = requests.get(url, timeout=300, stream=True)
        except requests.RequestException as exc:
            print(f"    network error: {exc}")
            continue

        if resp.status_code != 200:
            print(f"    HTTP {resp.status_code}")
            continue

        ct = resp.headers.get("Content-Type", "")
        if "xml" in ct.lower() or "html" in ct.lower():
            # Server returned an OWS exception document — print it and retry
            preview = resp.text[:600].replace("\n", " ")
            print(f"    WCS error response: {preview}")
            continue

        total = 0
        with open(out_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                fh.write(chunk)
                total += len(chunk)

        if total < 50_000:
            print(f"    suspiciously small file ({total} bytes) — likely error")
            os.remove(out_path)
            continue

        print(f"  {prop}: saved {total / 1024:.0f} KB -> {os.path.basename(out_path)}")
        return out_path

    print(f"  FATAL: all download attempts failed for '{prop}'", file=sys.stderr)
    sys.exit(1)


def main():
    print("=" * 55)
    print("  SoilGrids 2.0 WCS Download — Texas")
    print("=" * 55)
    print(f"  BBox: {TX_BBOX}")
    print(f"  Properties: {PROPERTIES}")
    print(f"  Output dir: {RAW_DIR}")
    print()

    for prop in PROPERTIES:
        download_property(prop)
        time.sleep(1.5)   # polite server pacing

    print("\nAll downloads complete.")


if __name__ == "__main__":
    main()
