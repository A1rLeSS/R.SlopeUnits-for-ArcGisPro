#!/usr/bin/env python
"""Compare two slope-unit polygon layers.

Metrics: unit counts/areas, area overlap, best-match coverage/purity,
object precision/recall/F1 at IoU thresholds, and boundary F1 with pixel
tolerance.  Designed for single-process reference vs tiled/parallel candidate.

Run with ArcGIS Pro Python.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

import numpy as np
import geopandas as gpd
import pandas as pd
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from scipy import ndimage


def load_layer(path, layer=None):
    g = gpd.read_file(path, layer=layer or "slope_units")
    if g.crs is None:
        raise SystemExit(f"Layer has no CRS: {path}")
    return g


def raster_labels(g, bounds, cell, shape, transform):
    shapes = ((geom, i + 1) for i, geom in enumerate(g.geometry)
              if geom is not None and not geom.is_empty)
    arr = rasterize(
        shapes, out_shape=shape, transform=transform, fill=0,
        all_touched=False, dtype="int32")
    return arr


def best_by_id(pair_ids, pair_inter, n, direction="ref"):
    best = np.zeros(n + 1, dtype=np.float64)
    best_id = np.zeros(n + 1, dtype=np.int32)
    if direction == "ref":
        ids = pair_ids[:, 0]
    else:
        ids = pair_ids[:, 1]
    np.maximum.at(best, ids, pair_inter)
    # ID of the best match: iterate pairs in descending area
    order = np.argsort(pair_inter)[::-1]
    assigned = np.zeros(n + 1, dtype=bool)
    for k in order:
        idx = ids[k]
        if not assigned[idx]:
            best_id[idx] = pair_ids[k, 1] if direction == "ref" else pair_ids[k, 0]
            assigned[idx] = True
    return best, best_id


def compare(ref_path, cand_path, out_dir, cell_size=10.0, tolerances=(1, 2, 5)):
    ref = load_layer(ref_path)
    cand = load_layer(cand_path)
    if ref.crs != cand.crs:
        cand = cand.to_crs(ref.crs)
    ref = ref[ref.geometry.notna() & ~ref.geometry.is_empty].copy()
    cand = cand[cand.geometry.notna() & ~cand.geometry.is_empty].copy()
    if ref.empty or cand.empty:
        raise SystemExit("Empty input layer")

    minx = min(ref.total_bounds[0], cand.total_bounds[0])
    miny = min(ref.total_bounds[1], cand.total_bounds[1])
    maxx = max(ref.total_bounds[2], cand.total_bounds[2])
    maxy = max(ref.total_bounds[3], cand.total_bounds[3])
    width = max(1, int(math.ceil((maxx - minx) / cell_size)))
    height = max(1, int(math.ceil((maxy - miny) / cell_size)))
    transform = from_bounds(minx, miny, maxx, maxy, width, height)
    shape = (height, width)

    R = raster_labels(ref, (minx, miny, maxx, maxy), cell_size, shape, transform)
    C = raster_labels(cand, (minx, miny, maxx, maxy), cell_size, shape, transform)
    valid = (R > 0) | (C > 0)

    r_area = np.bincount(R.ravel(), minlength=R.max() + 1).astype(np.float64)
    c_area = np.bincount(C.ravel(), minlength=C.max() + 1).astype(np.float64)
    r_area[0] = 0; c_area[0] = 0
    ref_total = float(r_area.sum()); cand_total = float(c_area.sum())

    # Pair intersections from sorted encoded labels (memory-safe).
    maxc = int(C.max())
    key = (R.astype(np.int64) * (maxc + 1) + C.astype(np.int64))[valid]
    uniq, counts = np.unique(key, return_counts=True)
    pair_ids = np.column_stack((uniq // (maxc + 1), uniq % (maxc + 1))).astype(np.int32)
    keep = (pair_ids[:, 0] > 0) & (pair_ids[:, 1] > 0)
    pair_ids = pair_ids[keep]
    pair_counts = counts[keep]
    pair_inter = pair_counts.astype(np.float64) * (cell_size * cell_size)

    # best overlap per reference/candidate
    best_ref, best_ref_c = best_by_id(pair_ids, pair_inter, int(R.max()), "ref")
    best_cand, best_cand_r = best_by_id(pair_ids, pair_inter, int(C.max()), "cand")
    covered_ref = float(best_ref[1:].sum())
    covered_cand = float(best_cand[1:].sum())

    # object IoU matches
    ref_areas = r_area[1:]; cand_areas = c_area[1:]
    ious = pair_inter / np.maximum(
        ref_areas[pair_ids[:, 0] - 1] + cand_areas[pair_ids[:, 1] - 1] - pair_inter, 1e-9)
    best_iou_ref = np.zeros(int(R.max()) + 1)
    best_iou_cand = np.zeros(int(C.max()) + 1)
    np.maximum.at(best_iou_ref, pair_ids[:, 0], ious)
    np.maximum.at(best_iou_cand, pair_ids[:, 1], ious)

    object_metrics = {}
    for th in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
        tp_r = int((best_iou_ref[1:] >= th).sum())
        tp_c = int((best_iou_cand[1:] >= th).sum())
        prec = tp_c / max(1, len(cand))
        rec = tp_r / max(1, len(ref))
        f1 = 2 * prec * rec / max(1e-9, prec + rec)
        object_metrics[f"iou_{th:.1f}"] = {
            "precision": prec, "recall": rec, "f1": f1,
            "matched_ref": tp_r, "matched_cand": tp_c,
        }

    # boundary F1 from label changes
    def boundary(a):
        b = np.zeros_like(a, dtype=bool)
        b[1:, :] |= a[1:, :] != a[:-1, :]
        b[:-1, :] |= a[:-1, :] != a[1:, :]
        b[:, 1:] |= a[:, 1:] != a[:, :-1]
        b[:, :-1] |= a[:, :-1] != a[:, 1:]
        return b & (a > 0)

    rb = boundary(R); cb = boundary(C)
    boundary_metrics = {}
    for tol in tolerances:
        rd = ndimage.binary_dilation(rb, iterations=int(tol))
        cd = ndimage.binary_dilation(cb, iterations=int(tol))
        tp = int((cb & rd).sum())
        prec = tp / max(1, int(cb.sum()))
        rec = int((rb & cd).sum()) / max(1, int(rb.sum()))
        f1 = 2 * prec * rec / max(1e-9, prec + rec)
        boundary_metrics[f"tolerance_{tol}"] = {
            "precision": prec, "recall": rec, "f1": f1,
        }

    def area_stats(g):
        a = g.geometry.area / 1e6
        return {
            "count": int(len(a)), "sum_km2": float(a.sum()),
            "mean_km2": float(a.mean()), "median_km2": float(a.median()),
            "min_km2": float(a.min()), "max_km2": float(a.max()),
            "p05_km2": float(a.quantile(0.05)), "p95_km2": float(a.quantile(0.95)),
        }

    # per-reference best match table
    rr = np.arange(1, int(R.max()) + 1)
    rows = []
    for rid, aid, iou in zip(rr, best_ref_c[1:], best_iou_ref[1:]):
        rows.append({
            "reference_id": int(rid),
            "candidate_id": int(aid),
            "reference_area_km2": float(r_area[rid] * cell_size * cell_size / 1e6),
            "intersection_km2": float(best_ref[rid] * cell_size * cell_size / 1e6),
            "best_iou": float(iou),
        })
    per_ref = pd.DataFrame(rows)

    result = {
        "reference": str(ref_path),
        "candidate": str(cand_path),
        "cell_size_m": cell_size,
        "reference_count": int(len(ref)),
        "candidate_count": int(len(cand)),
        "reference_area_km2": ref_total * cell_size * cell_size / 1e6,
        "candidate_area_km2": cand_total * cell_size * cell_size / 1e6,
        "area_coverage_ref": covered_ref / max(1e-9, ref_total * cell_size * cell_size),
        "area_purity_cand": covered_cand / max(1e-9, cand_total * cell_size * cell_size),
        "reference_stats": area_stats(ref),
        "candidate_stats": area_stats(cand),
        "object_metrics": object_metrics,
        "boundary_metrics": boundary_metrics,
        "note": "Raster comparison; boundary F1 uses pixel tolerance; inspect original PDFs/PDFs layers for topology.",
    }
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    (out / "compare_metrics.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    per_ref.to_csv(out / "per_reference_matches.csv", index=False, encoding="utf-8-sig")
    lines = [
        "# Slope unit comparison", "",
        f"- Reference: `{ref_path}`",
        f"- Candidate: `{cand_path}`",
        f"- Cell size: {cell_size} m", "",
        "| Item | Reference | Candidate |", "|---|---:|---:|",
        f"| Units | {len(ref)} | {len(cand)} |",
        f"| Area km² | {result['reference_area_km2']:.2f} | {result['candidate_area_km2']:.2f} |",
        f"| Median unit km² | {result['reference_stats']['median_km2']:.4f} | {result['candidate_stats']['median_km2']:.4f} |",
        f"| Max unit km² | {result['reference_stats']['max_km2']:.2f} | {result['candidate_stats']['max_km2']:.2f} |", "",
        f"- Area coverage of reference: **{result['area_coverage_ref']:.4f}**",
        f"- Area purity of candidate: **{result['area_purity_cand']:.4f}**", "",
        "## Object match (best IoU)", "",
        "| IoU | Precision | Recall | F1 |", "|---:|---:|---:|---:|",
    ]
    for k, v in object_metrics.items():
        lines.append(f"| {k[4:]} | {v['precision']:.4f} | {v['recall']:.4f} | {v['f1']:.4f} |")
    lines += ["", "## Boundary F1", "", "| Tolerance (cells) | Precision | Recall | F1 |", "|---:|---:|---:|---:|"]
    for k, v in boundary_metrics.items():
        lines.append(f"| {k.split('_')[-1]} | {v['precision']:.4f} | {v['recall']:.4f} | {v['f1']:.4f} |")
    (out / "compare_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in (
        "reference_count", "candidate_count", "area_coverage_ref",
        "area_purity_cand", "object_metrics", "boundary_metrics")},
        ensure_ascii=False, indent=2))
    print("OUT", out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reference", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cell-size", type=float, default=10.0)
    ap.add_argument("--tolerances", type=int, nargs="+", default=[1, 2, 5])
    args = ap.parse_args()
    compare(args.reference, args.candidate, args.out_dir,
            args.cell_size, tuple(args.tolerances))


if __name__ == "__main__":
    main()


