#!/usr/bin/env python3
"""
county_summary.py

Statewide county summary for the front page of the /openspace page (the map shown
while no county is selected). Writes two files to --out:

  county_summary.geojson  plain simplified county outlines (properties: key, name,
                          fips). Written only if missing, or with --refresh-boundaries.
  county_summary.json     {"updated", "nypad", "counties": {<key>: {...}}}, the figures
                          below, joined to the outlines by key. Written every run.

Figures per county, areas in square miles:

  land_sq_mi              total land (Census AREALAND)
  nypad_sq_mi             land in NYPAD (union of NYPAD polygons within the county,
                          so overlapping units are not counted twice)
  partial_nypad_sq_mi     open space parcels only partly in NYPAD (whole parcel area)
  partial_nypad_covered_sq_mi    the part of those parcels under NYPAD (parcel area x
                          nypad_share; already inside nypad_sq_mi)
  partial_nypad_uncovered_sq_mi  the rest of those parcels, not in NYPAD
  candidate_sq_mi         candidate open space not in NYPAD (open space parcels with
                          status "Not in NYPAD"; parcels listed only for being large
                          are left out and reported as large_parcel_sq_mi)
  in_nypad_parcels_sq_mi  open space parcels wholly or mostly in NYPAD (parcel area)

and derived percentages, for the map's radio buttons:

  pct_protected           nypad_sq_mi / land_sq_mi
  pct_effective           (nypad_sq_mi + candidate_sq_mi + partial_nypad_uncovered_sq_mi)
                          / land_sq_mi
  pct_candidate_in_nypad  in_nypad_parcels / (in_nypad + partial + candidate parcels)

The parcel figures come from <out>/<county>/parcels.csv, so build those first with
build_county.py. Counties not built yet get land and NYPAD figures only, with the
parcel figures and the two percentages that need them left null ("built": false).

Usage (from the nyseeds folder):
  python scripts/openspace/county_summary.py --nypad ../openspace/NYPAD_202604.gdb
  python scripts/openspace/county_summary.py --nypad ... --upload

With --upload, the data file always goes to R2 as <R2_PREFIX>/county_summary.json; the
outlines go up only if not already there (or with --refresh-boundaries). Same
environment variables as build_county.py.

Caveat: Census county polygons include inland and coastal water, while "land" is the
Census land area. NYPAD that lies under water is capped at the county's land area.
"""

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
import requests
import shapely

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_county as bc  # noqa: E402
import openspace_parcels as osp  # noqa: E402

SQM_PER_SQMI = 2_589_988.110336
ACRES_PER_SQMI = 640.0
SIMPLIFY_M = 150  # outline tolerance; fine at statewide zoom


def state_counties(state_fips, session):
    """All county polygons for the state from Census TIGERweb, with ALAND."""
    url = f"{osp.TIGER_BASE}/State_County/MapServer"
    info = session.get(url, params={"f": "json"}, timeout=60).json()
    lid = next(l["id"] for l in info["layers"] if l.get("name") == "Counties")
    g = osp.fetch_arcgis(f"{url}/{lid}", session=session, label="Counties",
                         where=f"STATE='{state_fips}'")
    if g.empty:
        raise RuntimeError(f"Census returned no counties for state {state_fips}")
    return osp.clean(g)


def parcel_stats(out, key):
    """Square miles of open space parcels by status for one built county, or None."""
    path = out / key / "parcels.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path, usecols=["parcel_acres", "nypad_status", "selected_by", "nypad_share"])
    sqmi = df["parcel_acres"].fillna(0) / ACRES_PER_SQMI
    large = df["selected_by"].fillna("") == "large parcel"
    by = lambda status: float(sqmi[(df["nypad_status"] == status) & ~large].sum())
    part = (df["nypad_status"] == "Partly in NYPAD") & ~large
    covered = float((sqmi[part] * df.loc[part, "nypad_share"].fillna(0).clip(0, 1)).sum())
    partial = by("Partly in NYPAD")
    return {
        "partial_nypad_covered_sq_mi": covered,
        "partial_nypad_uncovered_sq_mi": max(partial - covered, 0.0),
        "in_nypad_parcels_sq_mi": by("In NYPAD"),
        "partial_nypad_sq_mi": partial,
        "candidate_sq_mi": by("Not in NYPAD"),
        "large_parcel_sq_mi": float(sqmi[large].sum()),
    }


def pct(num, den):
    return round(100 * num / den, 2) if den else None


def summarize(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    config = json.loads(Path(args.config).read_text())
    state_fips = config.get("state_fips", "36")
    s = requests.Session()

    counties = state_counties(state_fips, s)
    aoi = counties.geometry.union_all()
    print("Reading NYPAD...", file=sys.stderr)
    nyp, _ = osp.read_nypad(args.nypad, args.nypad_layer, aoi, args.include_proclamation)
    nyp = osp.clean(nyp)
    print(f"  {len(nyp)} NYPAD polygons", file=sys.stderr)
    tree = shapely.STRtree(nyp.geometry.values)

    rows = []
    for c in counties.sort_values("BASENAME").itertuples():
        name = c.BASENAME
        key = bc.slug(name)
        land = float(c.AREALAND) / SQM_PER_SQMI
        hits = tree.query(c.geometry, predicate="intersects")
        if len(hits):
            u = shapely.union_all(shapely.make_valid(nyp.geometry.values[hits]))
            nypad = shapely.intersection(u, c.geometry).area / SQM_PER_SQMI
        else:
            nypad = 0.0
        nypad = min(nypad, land)
        ps = parcel_stats(out, key)
        row = {"key": key, "name": name, "fips": c.COUNTY, "built": ps is not None,
               "land_sq_mi": round(land, 2), "nypad_sq_mi": round(nypad, 2),
               "pct_protected": pct(nypad, land)}
        if ps:
            total = ps["in_nypad_parcels_sq_mi"] + ps["partial_nypad_sq_mi"] + ps["candidate_sq_mi"]
            row.update({k: round(v, 2) for k, v in ps.items()})
            row["pct_effective"] = pct(min(nypad + ps["candidate_sq_mi"] + ps["partial_nypad_uncovered_sq_mi"], land), land)
            row["pct_candidate_in_nypad"] = pct(ps["in_nypad_parcels_sq_mi"], total)
        else:
            row.update({"in_nypad_parcels_sq_mi": None, "partial_nypad_sq_mi": None,
                        "candidate_sq_mi": None, "partial_nypad_covered_sq_mi": None,
                        "partial_nypad_uncovered_sq_mi": None, "large_parcel_sq_mi": None,
                        "pct_effective": None, "pct_candidate_in_nypad": None})
        rows.append(row)
        print(f"  {name:<14} land {row['land_sq_mi']:>8,.1f}  NYPAD {row['nypad_sq_mi']:>8,.1f}"
              f"  partial {row['partial_nypad_sq_mi'] if ps else '-'}"
              f"  candidate {row['candidate_sq_mi'] if ps else '-'}", file=sys.stderr)

    # Boundaries change rarely, so they live in their own file, written only if missing.
    bpath = out / "county_summary.geojson"
    if args.refresh_boundaries or not bpath.exists():
        shapes = counties.sort_values("BASENAME").reset_index(drop=True)
        g = gpd.GeoDataFrame(
            {"key": [r["key"] for r in rows], "name": [r["name"] for r in rows],
             "fips": [r["fips"] for r in rows]},
            geometry=shapes.geometry.simplify(SIMPLIFY_M, preserve_topology=True),
            crs=osp.WORK_CRS).to_crs(4326)
        g["geometry"] = shapely.set_precision(g.geometry.values, 1e-5)
        bpath.write_text(json.dumps(json.loads(g.to_json(drop_id=True)), separators=(",", ":")))
        print(f"Wrote {bpath.resolve()}", file=sys.stderr)
    else:
        print(f"{bpath} exists, left as is (--refresh-boundaries to rebuild)", file=sys.stderr)

    # The figures, keyed by county key to join onto the boundaries.
    dpath = out / "county_summary.json"
    data = {"updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "nypad": Path(args.nypad).name,
            "counties": {r["key"]: {k: v for k, v in r.items() if k not in ("key", "fips")}
                         for r in rows}}
    dpath.write_text(json.dumps(data, separators=(",", ":")))
    print(f"Wrote {dpath.resolve()} ({len(rows)} counties)", file=sys.stderr)
    unbuilt = [r["name"] for r in rows if not r["built"]]
    if unbuilt:
        print(f"No parcel data yet (land and NYPAD only): {', '.join(unbuilt)}", file=sys.stderr)
    return bpath, dpath


def upload(bpath, dpath, force_boundaries):
    client = bc.r2_client()
    bucket = os.environ["R2_BUCKET"]
    prefix = os.environ.get("R2_PREFIX", "openspace")

    def put(path, ctype, cache):
        client.upload_file(str(path), bucket, f"{prefix}/{path.name}", ExtraArgs={
            "ContentType": ctype, "CacheControl": cache})
        print(f"Uploaded {prefix}/{path.name} to {bucket}", file=sys.stderr)

    put(dpath, "application/json", "public, max-age=300")
    try:
        client.head_object(Bucket=bucket, Key=f"{prefix}/{bpath.name}")
        remote = True
    except Exception:
        remote = False
    if force_boundaries or not remote:
        put(bpath, "application/geo+json", "public, max-age=86400")
    else:
        print(f"{prefix}/{bpath.name} already in R2, not replaced", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nypad", required=True, help="NYPAD file geodatabase (.gdb)")
    ap.add_argument("--nypad-layer", default=None)
    ap.add_argument("--include-proclamation", action="store_true")
    ap.add_argument("--config", default=str(bc.HERE / "counties.json"))
    ap.add_argument("--out", default="local/openspace",
                    help="Folder holding the built counties; the summary is written here")
    ap.add_argument("--refresh-boundaries", action="store_true",
                    help="Rewrite county_summary.geojson (and replace it in R2) even if it exists")
    ap.add_argument("--upload", action="store_true", help="Upload the summary to R2")
    args = ap.parse_args()
    bc.load_dotenv()
    bpath, dpath = summarize(args)
    if args.upload:
        upload(bpath, dpath, args.refresh_boundaries)


if __name__ == "__main__":
    main()
