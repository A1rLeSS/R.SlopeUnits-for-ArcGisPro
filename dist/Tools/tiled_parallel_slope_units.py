#!/usr/bin/env python
"""Experimental tiled/parallel slope-unit runner.

WARNING: slope units are not strictly tile-independent.  This runner processes
overlapping DEM tiles in separate processes, clips each result to its core tile,
and merges the pieces.  Unit boundaries can differ at seams; use
compare_slope_units.py against a single-process reference run before relying on
the result.

Run with the ArcGIS Pro Python (rasterio/geopandas required).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import rasterio
from rasterio.windows import Window, transform as window_transform
from shapely.geometry import box
from shapely import set_precision
import geopandas as gpd
import pandas as pd

HERE = Path(__file__).resolve().parent
ADDONS = HERE / "grass_addons" if (HERE / "grass_addons").exists() else HERE.parent / "BasinSlopeTools" / "Tools" / "grass_addons"
sys.path.insert(0, str(ADDONS))

from r_slopeunits_engine import run  # noqa: E402


def write_tile(src, window, out_path, tile_id):
    data = src.read(1, window=window)
    tr = window_transform(window, src.transform)
    profile = src.profile.copy()
    profile.update(
        driver="GTiff", height=data.shape[0], width=data.shape[1],
        transform=tr, compress="deflate", tiled=False,
    )
    with rasterio.open(out_path, "w", **profile) as dst:
        dst.write(data, 1)
    return out_path


def _worker(job):
    try:
        res = run(
            dem=job["dem"],
            out_gpkg=job["out"],
            thresh=job["thresh"],
            areamin=job["areamin"],
            cvmin=job["cvmin"],
            rf=job["rf"],
            maxiteration=job["maxiteration"],
            areamax=job["areamax"],
            convergence=job["convergence"],
            sfd=job["sfd"],
            cleansize=job["cleansize"],
            clean_method=job["clean_method"],
            grass_bat=job["grass"],
            epsg=job["epsg"],
            progress=None,
            threads=job["threads"],
        )
        return {"ok": True, "index": job["index"], "out": job["out"],
                "clean_failed": res.get("clean_failed", False),
                "stdout": res.get("stdout", "")[-2000:]}
    except BaseException as exc:
        return {"ok": False, "index": job["index"], "out": job["out"],
                "error": repr(exc)}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dem", required=True, help="GeoTIFF DEM (not ESRI Grid)")
    ap.add_argument("--out", required=True, help="merged output GPKG")
    ap.add_argument("--processes", type=int, default=4)
    ap.add_argument("--tile-size", type=int, default=2048)
    ap.add_argument("--overlap", type=int, default=256)
    ap.add_argument("--thresh", type=float, default=250000)
    ap.add_argument("--areamin", type=float, default=200000)
    ap.add_argument("--areamax", type=float, default=None)
    ap.add_argument("--cvmin", type=float, default=0.25)
    ap.add_argument("--rf", type=int, default=2)
    ap.add_argument("--maxiteration", type=int, default=50)
    ap.add_argument("--convergence", type=int, default=5)
    ap.add_argument("--clean-method", default="快速（方法1）")
    ap.add_argument("--cleansize", type=float, default=25000)
    ap.add_argument("--grass", default=None)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--sfd", action="store_true")
    ap.add_argument("--keep-tiles", action="store_true")
    args = ap.parse_args()

    if args.processes < 1 or args.processes > 16:
        raise SystemExit("--processes must be 1..16")
    if args.overlap < 0 or args.overlap >= args.tile_size:
        raise SystemExit("--overlap must be >=0 and < tile-size")

    tmp = Path(tempfile.mkdtemp(prefix="slu_tiles_"))
    try:
        with rasterio.open(args.dem) as src:
            if src.crs is None:
                raise SystemExit("DEM has no CRS")
            W, H = src.width, src.height
            epsg = src.crs.to_epsg() or 32648
            cores = []
            for y in range(0, H, args.tile_size):
                for x in range(0, W, args.tile_size):
                    w = min(args.tile_size, W - x)
                    h = min(args.tile_size, H - y)
                    core = Window(x, y, w, h)
                    core_bounds = rasterio.windows.bounds(core, src.transform)
                    bx = max(0, x - args.overlap)
                    by = max(0, y - args.overlap)
                    bw = min(W - bx, w + (x - bx) + args.overlap)
                    bh = min(H - by, h + (y - by) + args.overlap)
                    cores.append({
                        "core": core,
                        "core_bounds": core_bounds,
                        "buffer": Window(bx, by, bw, bh),
                    })
            if not cores:
                raise SystemExit("No tiles")

            jobs = []
            for i, item in enumerate(cores, 1):
                tile_dem = tmp / f"dem_{i:04d}.tif"
                tile_out = tmp / f"out_{i:04d}.gpkg"
                write_tile(src, item["buffer"], tile_dem, i)
                jobs.append({
                    "index": i, "dem": str(tile_dem), "out": str(tile_out),
                    "thresh": args.thresh, "areamin": args.areamin,
                    "areamax": args.areamax, "cvmin": args.cvmin,
                    "rf": args.rf, "maxiteration": args.maxiteration,
                    "convergence": args.convergence, "sfd": args.sfd,
                    "cleansize": args.cleansize,
                    "clean_method": args.clean_method,
                    "grass": args.grass, "epsg": int(epsg),
                    "threads": args.threads,
                })
            print(f"[tiled] {len(jobs)} tiles, {args.processes} processes", flush=True)

        results = []
        t0 = time.time()
        with ProcessPoolExecutor(max_workers=args.processes) as pool:
            futs = {pool.submit(_worker, j): j for j in jobs}
            for fut in as_completed(futs):
                r = fut.result()
                results.append(r)
                print(f"[tiled] {r['index']}/{len(jobs)} ok={r['ok']}", flush=True)
                if not r["ok"]:
                    print("[tiled] error:", r.get("error"), flush=True)
        bad = [r for r in results if not r["ok"]]
        if bad:
            raise SystemExit(f"{len(bad)} tile(s) failed")
        print(f"[tiled] create/clean done in {int(time.time()-t0)} s", flush=True)

        parts = []
        for item, job in zip(cores, jobs):
            gpkg = job["out"]
            if not os.path.exists(gpkg):
                print("[tiled] missing", gpkg, flush=True)
                continue
            g = gpd.read_file(gpkg, layer="slope_units")
            if g.empty:
                continue
            core_box = box(*item["core_bounds"])
            geoms = []
            for geom in g.geometry:
                if geom is None or geom.is_empty:
                    geoms.append(None)
                    continue
                q = geom.intersection(core_box)
                if q.is_empty:
                    q = None
                elif not q.is_valid:
                    q = q.make_valid()
                geoms.append(q)
            g["geometry"] = geoms
            g = g[g.geometry.notna()].copy()
            if g.empty:
                continue
            g["source_tile"] = item["core"].col_off // args.tile_size + 1 + \
                (item["core"].row_off // args.tile_size) * 1000
            parts.append(g)
        if not parts:
            raise SystemExit("No output polygons")
        out = gpd.GeoDataFrame(pd.concat(parts, ignore_index=True), crs=parts[0].crs)
        out["geometry"] = [
            set_precision(g, 0.01) if g is not None and not g.is_empty else g
            for g in out.geometry
        ]
        out = out[~out.geometry.is_empty & out.geometry.notna()].copy()
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        out.to_file(args.out, layer="slope_units", driver="GPKG")
        meta = {
            "mode": "tiled_parallel_experimental",
            "dem": os.path.abspath(args.dem),
            "output": os.path.abspath(args.out),
            "tile_size": args.tile_size,
            "overlap": args.overlap,
            "processes": args.processes,
            "tiles": len(jobs),
            "units": int(len(out)),
            "parameters": vars(args),
            "warning": "Tile seams can change slope-unit boundaries; compare with a single-process run.",
        }
        Path(os.path.splitext(args.out)[0] + "_tiled_manifest.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[tiled] wrote {args.out}: {len(out)} units", flush=True)
    finally:
        if args.keep_tiles:
            print("[tiled] kept", tmp, flush=True)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()

