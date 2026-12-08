# -*- coding: utf-8 -*-
"""ArcGIS Pro Python Toolbox: R.slopeunits (GRASS backend)."""
import datetime
import csv
import contextlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import itertools
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile

import arcpy

TOOL_VERSION = "0.8.6"
TOOLS_REVISION = "2026-12-08.1"


def _install_language():
    """Read the language selected by the Windows installer."""
    try:
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            path = os.path.join(local, "BasinSlopeTools", "install_language.txt")
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8", errors="replace") as stream:
                    value = stream.read().strip().lower()
                if value in ("zh", "en"):
                    return value
    except Exception:
        pass
    return "zh"


LANGUAGE = _install_language()


def _T(en, zh):
    return zh if LANGUAGE == "zh" else en

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_DIR = os.path.join(HERE, "grass_addons")
if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)
from r_slopeunits_engine import run, default_grass  # noqa: E402


def _python_executable():
    """Return the ArcGIS Pro Python, not ArcGISPro.exe.

    Inside a Python Toolbox execute(), sys.executable is usually
    D:\\ArcGISPro\\bin\\ArcGISPro.exe.  Launching it with script arguments
    starts a second ArcGIS Pro process and the tool appears to hang.
    """
    exe = sys.executable or ""
    if os.path.basename(exe).lower().startswith("python"):
        return exe
    candidates = []
    exe_dir = os.path.dirname(exe)
    if exe_dir:
        candidates.extend([
            os.path.join(exe_dir, "Python", "envs", "arcgispro-py3", "python.exe"),
            os.path.join(os.path.dirname(exe_dir), "Python", "envs",
                         "arcgispro-py3", "python.exe"),
        ])
    candidates.extend([
        os.path.join(sys.prefix, "python.exe"),
        os.path.join(os.environ.get("CONDA_PREFIX", ""), "python.exe"),
        r"D:\ArcGISPro\bin\Python\envs\arcgispro-py3\python.exe",
    ])
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    raise RuntimeError(
        "找不到 ArcGIS Pro 的 python.exe；请确认 ArcGIS Pro Python 环境完整。")

PRESETS = {
    "自定义": None,
    "13m / 2km²": {
        "thresh": 250000, "areamin": 200000, "cvmin": 0.25, "rf": 2,
        "maxiteration": 50, "convergence": 5, "cleansize": 25000,
    },
    "30m / 5km²": {
        "thresh": 500000, "areamin": 500000, "cvmin": 0.25, "rf": 2,
        "maxiteration": 50, "convergence": 5, "cleansize": 50000,
    },
    "快速预览": {
        "thresh": 50000, "areamin": 50000, "cvmin": 0.20, "rf": 2,
        "maxiteration": 10, "convergence": 5, "cleansize": 5000,
    },
}


def _percentile(values, p):
    if not values:
        return None
    vals = sorted(values)
    if len(vals) == 1:
        return vals[0]
    k = (len(vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def _environment_info(grass_bat=None):
    info = {
        "tool_version": TOOL_VERSION,
        "tools_revision": TOOLS_REVISION,
        "python": sys.version.split()[0],
        "platform": sys.platform,
    }
    try:
        install = arcpy.GetInstallInfo()
        info["arcgis_pro_version"] = install.get("Version")
    except Exception:
        pass
    try:
        if grass_bat:
            grass_root = os.path.dirname(os.path.dirname(os.path.abspath(grass_bat)))
            version_file = os.path.join(grass_root, "VERSIONNUMBER")
            if os.path.exists(version_file):
                with open(version_file, "r", encoding="utf-8", errors="replace") as f:
                    info["grass_version"] = f.read().strip()
    except Exception:
        pass
    return info


def _render_preview(fc, output_png, value_field, area_field, max_polygons=30000):
    """Render a slope-unit preview PNG for the quality report."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.collections import PolyCollection
        from matplotlib import colors as mcolors
        from matplotlib import colormaps
        import numpy as np

        total = int(arcpy.GetCount_management(fc).getOutput(0))
        stride = max(1, int(math.ceil(total / float(max_polygons))))
        field = value_field or area_field
        if not field:
            return None
        polygons = []
        values = []
        minx = miny = float("inf")
        maxx = maxy = float("-inf")
        with arcpy.da.SearchCursor(fc, ["SHAPE@", field]) as cursor:
            for idx, row in enumerate(cursor):
                if idx % stride:
                    continue
                shape, value = row
                if shape is None:
                    continue
                try:
                    parts = list(shape)
                except Exception:
                    parts = [shape]
                for part in parts:
                    points = []
                    for point in part:
                        if point is None:
                            continue
                        points.append((point.X, point.Y))
                        minx = min(minx, point.X)
                        maxx = max(maxx, point.X)
                        miny = min(miny, point.Y)
                        maxy = max(maxy, point.Y)
                    if len(points) >= 3:
                        polygons.append(points)
                        values.append(float(value) if value is not None else 0.0)
        if not polygons:
            return None

        values = np.asarray(values, dtype=float)
        norm = mcolors.Normalize(vmin=float(np.nanmin(values)),
                                 vmax=float(np.nanmax(values)))
        cmap = colormaps["viridis"]
        facecolors = cmap(norm(values))
        fig, ax = plt.subplots(figsize=(10, 8))
        collection = PolyCollection(polygons, facecolors=facecolors,
                                    edgecolors="none", linewidths=0)
        ax.add_collection(collection)
        ax.set_xlim(minx, maxx)
        ax.set_ylim(miny, maxy)
        ax.set_aspect("equal")
        ax.axis("off")
        title = "Slope units preview"
        if stride > 1:
            title += " (sampled {0}/{1})".format(len(polygons), total)
        ax.set_title(title + "  |  {0} units".format(total))
        sm = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
        sm.set_array([])
        cbar = fig.colorbar(sm, ax=ax, shrink=0.65, pad=0.02)
        cbar.set_label(value_field or area_field)
        fig.tight_layout()
        fig.savefig(output_png, dpi=120, bbox_inches="tight")
        plt.close(fig)
        return output_png
    except Exception as exc:
        try:
            arcpy.AddWarning("生成结果预览图失败: " + str(exc))
        except Exception:
            pass
        return None


def _quality_assessment(areas, cvars, compactness, params, clean_failed):
    """综合生成效果指标：CVAR 合格率 + 面积合格率 + clean 状态。"""
    def number(key):
        try:
            value = params.get(key)
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    cvmin = number("cvmin")
    areamin = number("areamin")
    areamax = number("areamax")

    cvar_pass_rate = None
    cvar_ok = 0
    if cvars and cvmin is not None:
        cvar_ok = sum(1 for value in cvars if value <= cvmin + 1e-9)
        cvar_pass_rate = cvar_ok / len(cvars)

    area_pass_rate = None
    area_ok = 0
    if areas and areamin is not None:
        if areamax is not None:
            area_ok = sum(1 for value in areas if areamin <= value <= areamax)
        else:
            area_ok = sum(1 for value in areas if value >= areamin)
        area_pass_rate = area_ok / len(areas)

    shape_threshold = 0.20
    shape_pass_rate = None
    shape_ok = 0
    sliver_rate = None
    if compactness:
        shape_ok = sum(1 for value in compactness if value >= shape_threshold)
        shape_pass_rate = shape_ok / len(compactness)
        sliver_rate = sum(1 for value in compactness if value < 0.15) / len(compactness)

    components = []
    if cvar_pass_rate is not None:
        components.append((0.45, cvar_pass_rate))
    if area_pass_rate is not None:
        components.append((0.25, area_pass_rate))
    if shape_pass_rate is not None:
        components.append((0.20, shape_pass_rate))
    if not components:
        return {
            "score": None, "grade": "不可评估",
            "cvar_pass_rate": None, "cvar_ok": 0,
            "area_pass_rate": None, "area_ok": 0,
            "shape_pass_rate": None, "shape_ok": 0,
            "sliver_rate": None, "shape_threshold": shape_threshold,
            "method": "缺少 CVAR/AREA_M2/几何字段，无法计算综合评分",
        }

    # clean 失败使用原始单元，扣 10 分权重。
    components.append((0.10, 0.0 if clean_failed else 1.0))
    weight = sum(item[0] for item in components)
    score = round(100.0 * sum(w * value for w, value in components) / weight, 1)
    if score >= 85:
        grade = "优"
    elif score >= 70:
        grade = "良"
    elif score >= 55:
        grade = "合格"
    else:
        grade = "需检查"
    return {
        "score": score,
        "grade": grade,
        "cvar_pass_rate": cvar_pass_rate,
        "cvar_ok": cvar_ok,
        "area_pass_rate": area_pass_rate,
        "area_ok": area_ok,
        "shape_pass_rate": shape_pass_rate,
        "shape_ok": shape_ok,
        "sliver_rate": sliver_rate,
        "shape_threshold": shape_threshold,
        "method": "CVAR 45% + 面积 25% + 形状紧凑度 20%（PP≥0.20）+ clean 10%",
    }


@contextlib.contextmanager
def _file_lock(path, timeout=15.0):
    """Cross-process lock for JSON state/history files."""
    lock_path = path + ".lock"
    deadline = time.time() + timeout
    fd = None
    while fd is None:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() >= deadline:
                raise TimeoutError("等待文件锁超时: " + lock_path)
            time.sleep(0.25)
    try:
        yield
    finally:
        try:
            os.close(fd)
        finally:
            try:
                os.remove(lock_path)
            except OSError:
                pass


def _read_json_locked(path):
    try:
        with _file_lock(path):
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
    except Exception:
        pass
    return None


def _write_json_locked(path, value):
    with _file_lock(path):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def _topology_metrics(fc):
    """Cheap topology checks: self/geometry errors and overlap area ratio."""
    result = {"invalid_geometry": None, "overlap_ratio": None,
              "note": "gap analysis is not performed by this release"}
    suffix = str(os.getpid())
    try:
        table = "in_memory/bst_geomcheck_" + suffix
        try:
            arcpy.management.Delete(table)
        except Exception:
            pass
        arcpy.management.CheckGeometry(fc, table)
        result["invalid_geometry"] = int(
            arcpy.GetCount_management(table).getOutput(0))
    except Exception as exc:
        result["invalid_geometry_error"] = str(exc)

    try:
        area_sum = 0.0
        with arcpy.da.SearchCursor(fc, ["SHAPE@AREA"]) as cursor:
            for row in cursor:
                if row[0]:
                    area_sum += float(row[0])
        union_fc = "in_memory/bst_union_" + suffix
        try:
            arcpy.management.Delete(union_fc)
        except Exception:
            pass
        arcpy.management.Dissolve(fc, union_fc)
        union_area = 0.0
        with arcpy.da.SearchCursor(union_fc, ["SHAPE@AREA"]) as cursor:
            for row in cursor:
                if row[0]:
                    union_area += float(row[0])
        if area_sum > 0:
            result["overlap_ratio"] = max(
                0.0, min(1.0, (area_sum - union_area) / area_sum))
    except Exception as exc:
        result["overlap_error"] = str(exc)
    return result


def _export_deliverables(fc, out_gpkg, formats, quality, manifest_path,
                         gdb_fc=None, make_bundle=True):
    """Create optional Shapefile/GeoJSON/CSV exports and a one-click ZIP bundle."""
    base = os.path.splitext(out_gpkg)[0]
    export_dir = base + "_exports"
    os.makedirs(export_dir, exist_ok=True)
    exported = []
    formats = [str(item).strip() for item in (formats or []) if str(item).strip()]

    if "Shapefile" in formats:
        try:
            arcpy.conversion.FeatureClassToShapefile(fc, export_dir)
            exported.append(os.path.join(export_dir, "slope_units.shp"))
        except Exception as exc:
            arcpy.AddWarning("Shapefile 导出失败: " + str(exc))

    if "GeoJSON" in formats:
        try:
            path = os.path.join(export_dir, "slope_units_geo.geojson")
            if os.path.exists(path):
                os.remove(path)
            arcpy.conversion.FeaturesToJSON(
                fc, path, "FORMATTED", "NO_Z_VALUES", "NO_M_VALUES",
                "GEOJSON")
            exported.append(path)
        except Exception as exc:
            arcpy.AddWarning("GeoJSON 导出失败: " + str(exc))

    if "CSV" in formats:
        try:
            path = os.path.join(export_dir, "slope_units.csv")
            field_names = [
                field.name for field in arcpy.ListFields(fc)
                if field.type not in ("Geometry", "Blob", "Raster")]
            with open(path, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(field_names)
                with arcpy.da.SearchCursor(fc, field_names) as cursor:
                    for row in cursor:
                        writer.writerow(row)
            exported.append(path)
        except Exception as exc:
            arcpy.AddWarning("CSV 属性导出失败: " + str(exc))

    bundle_path = base + "_bundle.zip"
    if not make_bundle:
        return None, exported
    try:
        with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_DEFLATED) as bundle:
            if os.path.isfile(out_gpkg):
                bundle.write(out_gpkg, os.path.basename(out_gpkg))
            if gdb_fc and os.path.isdir(os.path.dirname(gdb_fc)):
                gdb_dir = os.path.dirname(gdb_fc)
                for root, _, files in os.walk(gdb_dir):
                    for name in files:
                        full = os.path.join(root, name)
                        bundle.write(full, os.path.relpath(full, os.path.dirname(gdb_dir)))
            if os.path.isdir(export_dir):
                for name in os.listdir(export_dir):
                    full = os.path.join(export_dir, name)
                    if os.path.isfile(full):
                        bundle.write(full, os.path.join(
                            os.path.basename(export_dir), name))
            if quality:
                for key in ("html", "json", "csv", "preview"):
                    item = (quality.get("paths") or {}).get(key)
                    if item and os.path.exists(item):
                        bundle.write(item, os.path.basename(item))
            if manifest_path and os.path.exists(manifest_path):
                bundle.write(manifest_path, os.path.basename(manifest_path))
        arcpy.AddMessage("成果包: " + bundle_path)
    except Exception as exc:
        arcpy.AddWarning("成果包生成失败: " + str(exc))
        bundle_path = None
    return bundle_path, exported


def _quality_report(out_gpkg, dem, params, clean_failed, elapsed, gdb_fc,
                    grass_bat=None):
    """生成质量报告：HTML/JSON/CSV/PNG，并复制最新报告供插件按钮显示。"""
    fc = os.path.join(out_gpkg, "slope_units")
    if not arcpy.Exists(fc):
        fc = out_gpkg

    fields = [f.name for f in arcpy.ListFields(fc)]
    area_field = next((f for f in fields if f.upper() == "AREA_M2"), None)
    cvar_field = next(
        (f for f in fields if f.upper() in ("CVAR", "CVAR_AVG", "CVAR_AVERAGE")),
        None)
    feature_count = 0
    try:
        feature_count = int(arcpy.GetCount_management(fc).getOutput(0))
    except Exception:
        pass

    areas = []
    cvars = []
    try:
        cursor_fields = [area_field] if area_field else []
        if cvar_field:
            cursor_fields.append(cvar_field)
        if cursor_fields:
            with arcpy.da.SearchCursor(fc, cursor_fields) as cursor:
                for row in cursor:
                    if area_field and row[0] is not None:
                        areas.append(float(row[0]))
                    if cvar_field:
                        idx = 1 if area_field else 0
                        if row[idx] is not None:
                            cvars.append(float(row[idx]))
    except Exception as exc:
        arcpy.AddWarning(f"质量报告读取属性失败: {exc}")

    compactness = []
    try:
        with arcpy.da.SearchCursor(fc, ["SHAPE@AREA", "SHAPE@LENGTH"]) as cursor:
            for shape_area, shape_length in cursor:
                if shape_area and shape_length and shape_length > 0:
                    value = 4.0 * math.pi * float(shape_area) / (
                        float(shape_length) ** 2)
                    compactness.append(max(0.0, min(1.0, value)))
    except Exception as exc:
        arcpy.AddWarning(f"质量报告读取几何失败: {exc}")

    topology = _topology_metrics(fc)

    def stat_block(values):
        if not values:
            return {"count": 0}
        return {
            "count": len(values),
            "min": min(values),
            "max": max(values),
            "mean": statistics.mean(values),
            "median": statistics.median(values),
            "p05": _percentile(values, 0.05),
            "p95": _percentile(values, 0.95),
            "sum": sum(values),
        }

    area_stats = stat_block(areas)
    cvar_stats = stat_block(cvars)
    compactness_stats = stat_block(compactness)
    assessment = _quality_assessment(areas, cvars, compactness, params, clean_failed)
    report = {
        "generated": datetime.datetime.now().isoformat(timespec="seconds"),
        "dem": os.path.abspath(dem),
        "output": os.path.abspath(out_gpkg),
        "output_gdb": os.path.abspath(gdb_fc) if gdb_fc else None,
        "feature_count": feature_count,
        "clean_failed": bool(clean_failed),
        "elapsed_seconds": round(elapsed, 2),
        "area_m2": area_stats,
        "cvar": cvar_stats,
        "compactness": compactness_stats,
        "topology": topology,
        "assessment": assessment,
        "environment": _environment_info(grass_bat),
        "parameters": params,
    }

    base = os.path.splitext(out_gpkg)[0]
    json_path = base + "_quality_report.json"
    html_path = base + "_quality_report.html"
    csv_path = base + "_quality_report.csv"
    preview_path = base + "_preview.png"
    preview = _render_preview(fc, preview_path, cvar_field, area_field)
    report["preview"] = preview

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("metric,value\n")
        f.write(f"feature_count,{report['feature_count']}\n")
        f.write(f"elapsed_seconds,{report['elapsed_seconds']}\n")
        f.write(f"quality_score,{assessment.get('score')}\n")
        f.write(f"quality_grade,{assessment.get('grade')}\n")
        f.write(f"cvar_pass_rate,{assessment.get('cvar_pass_rate')}\n")
        f.write(f"area_pass_rate,{assessment.get('area_pass_rate')}\n")
        f.write(f"shape_pass_rate,{assessment.get('shape_pass_rate')}\n")
        f.write(f"sliver_rate,{assessment.get('sliver_rate')}\n")
        f.write(f"invalid_geometry_count,{topology.get('invalid_geometry')}\n")
        f.write(f"overlap_ratio,{topology.get('overlap_ratio')}\n")
        for key, value in area_stats.items():
            f.write(f"area_{key},{value}\n")
        for key, value in cvar_stats.items():
            f.write(f"cvar_{key},{value}\n")
        for key, value in compactness_stats.items():
            f.write(f"compactness_{key},{value}\n")

    def fmt(value, digits=2):
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.{digits}f}"
        return str(value)

    def pct(value):
        if value is None:
            return "—"
        return f"{value * 100:.1f}%"

    rows = [
        ("生成效果综合评分", "—" if assessment.get("score") is None
         else f"{assessment['score']:.1f} / 100"),
        ("生成质量等级", assessment.get("grade") or "—"),
        ("CVAR 合格率", pct(assessment.get("cvar_pass_rate"))),
        ("面积合格率", pct(assessment.get("area_pass_rate"))),
        ("形状紧凑合格率 (PP≥0.20)", pct(assessment.get("shape_pass_rate"))),
        ("狭长单元比例 (PP<0.15)", pct(assessment.get("sliver_rate"))),
        ("单元数量", report["feature_count"]),
        ("运行耗时 (s)", report["elapsed_seconds"]),
        ("clean 状态", "失败（使用 raw）" if clean_failed else "成功"),
        ("面积 min (m²)", fmt(area_stats.get("min"))),
        ("面积 mean (m²)", fmt(area_stats.get("mean"))),
        ("面积 median (m²)", fmt(area_stats.get("median"))),
        ("面积 P95 (m²)", fmt(area_stats.get("p95"))),
        ("面积 max (m²)", fmt(area_stats.get("max"))),
        ("CVAR mean", fmt(cvar_stats.get("mean"), 4)),
        ("CVAR P95", fmt(cvar_stats.get("p95"), 4)),
        ("紧凑度 mean", fmt(compactness_stats.get("mean"), 4)),
        ("紧凑度 median", fmt(compactness_stats.get("median"), 4)),
        ("无效几何数量", fmt(topology.get("invalid_geometry"))),
        ("重叠面积比例", fmt(topology.get("overlap_ratio"), 6)),
    ]
    rows_html = "\n".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in rows)
    params_html = "\n".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in params.items())
    env_html = "\n".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in (report.get("environment") or {}).items())
    preview_html = ""
    if preview and os.path.exists(preview):
        try:
            import base64
            with open(preview, "rb") as image_file:
                encoded = base64.b64encode(image_file.read()).decode("ascii")
            preview_html = (
                '<h2>结果预览</h2>'
                '<p><img alt="Slope units preview" style="max-width:100%;height:auto;" '
                'src="data:image/png;base64,' + encoded + '"></p>')
        except Exception as exc:
            arcpy.AddWarning("嵌入预览图失败: " + str(exc))
    page = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>R.slopeunits 质量报告</title>
<style>
body {{ font-family: 'Microsoft YaHei', Arial, sans-serif; margin: 28px; color: #222; }}
h1 {{ font-size: 24px; }} h2 {{ font-size: 17px; margin-top: 24px; }}
table {{ border-collapse: collapse; width: 100%; margin-top: 8px; }}
th, td {{ border: 1px solid #ddd; padding: 7px 10px; text-align: left; }}
th {{ background: #f3f6fa; width: 35%; }}
.warn {{ color: #b00020; font-weight: bold; }}
</style></head><body>
<h1>R.slopeunits 斜坡单元质量报告</h1>
<p>生成时间：{html.escape(report['generated'])}</p>
<p>DEM：{html.escape(report['dem'])}</p>
<p>输出：{html.escape(report['output'])}</p>
<p><b>生成效果综合评分：</b>{html.escape(str(assessment.get('score') if assessment.get('score') is not None else '—'))}
 / 100 &nbsp; <b>等级：</b>{html.escape(str(assessment.get('grade') or '—'))}</p>
<p>评分方法：{html.escape(str(assessment.get('method') or ''))}</p>
{preview_html}
<h2>质量指标</h2><table>{rows_html}</table>
<h2>运行参数</h2><table>{params_html}</table>
<h2>环境与版本</h2><table>{env_html}</table>
</body></html>"""
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(page)

    latest_dir = os.path.join(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()),
                              "BasinSlopeTools")
    history_dir = os.path.join(latest_dir, "reports")
    os.makedirs(history_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_",
                  os.path.splitext(os.path.basename(out_gpkg))[0]).strip("_") or "report"
    hist_html = os.path.join(history_dir, f"{stamp}_{safe}.html")
    hist_json = os.path.join(history_dir, f"{stamp}_{safe}.json")
    hist_preview = os.path.join(history_dir, f"{stamp}_{safe}_preview.png") if preview else None
    shutil.copyfile(html_path, hist_html)
    shutil.copyfile(json_path, hist_json)
    if preview and os.path.exists(preview):
        shutil.copyfile(preview, hist_preview)

    history_path = os.path.join(latest_dir, "quality_reports.json")
    entries = _read_json_locked(history_path)
    if not isinstance(entries, list):
        entries = []
    previous = entries[-1] if entries else None
    compare_html = None
    if previous:
        try:
            with open(previous["json"], "r", encoding="utf-8") as f:
                prev = json.load(f)
            cur_rows = [
                ("生成效果评分", assessment.get("score")),
                ("单元数量", report.get("feature_count")),
                ("运行耗时 (s)", report.get("elapsed_seconds")),
                ("面积均值 (m²)", (report.get("area_m2") or {}).get("mean")),
                ("CVAR 均值", (report.get("cvar") or {}).get("mean")),
            ]
            prev_rows = [
                (prev.get("assessment") or {}).get("score"),
                prev.get("feature_count"),
                prev.get("elapsed_seconds"),
                (prev.get("area_m2") or {}).get("mean"),
                (prev.get("cvar") or {}).get("mean"),
            ]
            trs = []
            for (label, cur), old in zip(cur_rows, prev_rows):
                if isinstance(cur, float) and isinstance(old, float):
                    delta = f"{cur - old:+.3f}"
                else:
                    delta = "—"
                trs.append(
                    f"<tr><th>{html.escape(label)}</th>"
                    f"<td>{html.escape(str(old))}</td>"
                    f"<td>{html.escape(str(cur))}</td>"
                    f"<td>{html.escape(delta)}</td></tr>")
            compare_html = os.path.join(history_dir, f"{stamp}_{safe}_compare.html")
            with open(compare_html, "w", encoding="utf-8") as f:
                f.write(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>质量报告对比</title>
<style>body{{font-family:'Microsoft YaHei',Arial;margin:28px}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ddd;padding:7px 10px;text-align:left}}
th{{background:#f3f6fa;width:28%}}</style></head><body>
<h1>质量报告对比</h1>
<p>当前：{html.escape(stamp)}</p>
<p>上一份：{html.escape(str(previous.get('label', '')))}</p>
<table><tr><th>指标</th><th>上一份</th><th>当前</th><th>变化</th></tr>
{''.join(trs)}</table></body></html>""")
        except Exception:
            compare_html = None
    entries.append({
        "label": f"{safe} · {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "html": hist_html,
        "json": hist_json,
        "compare_html": compare_html,
    })
    dropped = entries[:-50] if len(entries) > 50 else []
    entries = entries[-50:]
    history_written = False
    try:
        _write_json_locked(history_path, entries)
        history_written = True
    except Exception as exc:
        arcpy.AddWarning("质量报告历史写入失败: " + str(exc))
    # 历史索引只保留 50 条，同时清理被淘汰的历史文件，避免无限增长。
    if history_written:
        history_root = os.path.abspath(history_dir) + os.sep
        for old in dropped:
            for key in ("html", "json", "compare_html"):
                old_path = old.get(key)
                if not old_path:
                    continue
                try:
                    if os.path.abspath(old_path).startswith(history_root):
                        os.remove(old_path)
                except Exception:
                    pass
    shutil.copyfile(html_path, os.path.join(latest_dir, "latest_quality_report.html"))
    shutil.copyfile(json_path, os.path.join(latest_dir, "latest_quality_report.json"))
    if preview and os.path.exists(preview):
        shutil.copyfile(preview, os.path.join(latest_dir, "latest_preview.png"))

    report["paths"] = {
        "html": html_path, "json": json_path, "csv": csv_path,
        "preview": preview,
        "history_html": hist_html, "history_json": hist_json,
        "history_preview": hist_preview,
        "compare_html": compare_html, "history_index": history_path,
        "label": entries[-1]["label"],
    }
    return report


class Toolbox(object):
    def __init__(self):
        self.label = _T("R.slopeunits slope units", "R.slopeunits 斜坡单元")
        self.alias = "r_slopeunits"
        self.tools = [SlopeUnits, BatchSlopeUnits, SweepSlopeUnits,
                      CompareSlopeUnits]


class SlopeUnits(object):
    def __init__(self):
        self.label = _T("Generate slope units (R.slopeunits)", "生成斜坡单元 (R.slopeunits)")
        self.description = _T("Generate slope units with GRASS r.slopeunits.create/clean inside ArcGIS Pro.", "在 ArcGIS Pro 内调用 GRASS r.slopeunits.create/clean 生成斜坡单元")
        self.canRunInBackground = False
        self._last_preset = None

    def getParameterInfo(self):
        dem = arcpy.Parameter(
            displayName=_T("Choice 1: DEM file (TIF/IMG/ASC)", "方式 1：DEM 文件（TIF/IMG/ASC）"), name="dem", datatype="DEFile",
            parameterType="Optional", direction="Input")
        dem.filter.list = ["tif", "tiff", "img", "asc"]

        out_gpkg = arcpy.Parameter(
            displayName=_T("Output GeoPackage", "输出 GeoPackage"), name="out_gpkg", datatype="DEFile",
            parameterType="Required", direction="Output")
        out_gpkg.filter.list = ["gpkg"]

        grass_bat = arcpy.Parameter(
            displayName=_T("GRASS grass85.bat (optional)", "GRASS grass85.bat（可选）"), name="grass_bat",
            datatype="DEFile", parameterType="Optional", direction="Input")
        grass_bat.filter.list = ["bat"]

        epsg = arcpy.Parameter(
            displayName=_T("DEM EPSG (optional; auto-read; must match DEM)", "DEM EPSG（可选，自动读取；必须与 DEM 一致）"), name="epsg",
            datatype="GPLong", parameterType="Optional", direction="Input")

        preset = arcpy.Parameter(
            displayName=_T("Parameter preset", "参数预设"), name="preset", datatype="GPString",
            parameterType="Required", direction="Input")
        preset.filter.list = list(PRESETS.keys())
        preset.value = "自定义"

        thresh = arcpy.Parameter(
            displayName=_T("Initial threshold thresh (m²)", "初始阈值 thresh (m²)"), name="thresh",
            datatype="GPDouble", parameterType="Required", direction="Input")
        thresh.value = 250000

        areamin = arcpy.Parameter(
            displayName=_T("Minimum area areamin (m²)", "最小面积 areamin (m²)"), name="areamin",
            datatype="GPDouble", parameterType="Required", direction="Input")
        areamin.value = 200000

        areamax = arcpy.Parameter(
            displayName=_T("Maximum area areamax (m², optional)", "最大面积 areamax (m²，可选)"), name="areamax",
            datatype="GPDouble", parameterType="Optional", direction="Input")

        cvmin = arcpy.Parameter(
            displayName=_T("Aspect circular variance threshold cvmin (0-1)", "坡向圆方差阈值 cvmin (0-1)"), name="cvmin",
            datatype="GPDouble", parameterType="Required", direction="Input")
        cvmin.value = 0.25

        rf = arcpy.Parameter(
            displayName=_T("Threshold reduction factor rf", "阈值递减因子 rf"), name="rf",
            datatype="GPLong", parameterType="Required", direction="Input")
        rf.value = 2

        maxiteration = arcpy.Parameter(
            displayName=_T("Maximum iterations maxiteration", "最大迭代次数 maxiteration"), name="maxiteration",
            datatype="GPLong", parameterType="Required", direction="Input")
        maxiteration.value = 50

        convergence = arcpy.Parameter(
            displayName=_T("MFD convergence factor convergence (1-10)", "MFD 收敛因子 convergence (1-10)"), name="convergence",
            datatype="GPLong", parameterType="Required", direction="Input")
        convergence.value = 5

        sfd = arcpy.Parameter(
            displayName=_T("Use SFD (D8); MFD is default", "使用 SFD (D8)，默认 MFD"), name="sfd",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        sfd.value = False

        cleansize = arcpy.Parameter(
            displayName=_T("Small-unit cleaning area cleansize (m²)", "清理小单元面积 cleansize (m²)"), name="cleansize",
            datatype="GPLong", parameterType="Required", direction="Input")
        cleansize.value = 25000

        clean_method = arcpy.Parameter(
            displayName=_T("Cleaning method", "清理方法 clean method"), name="clean_method",
            datatype="GPString", parameterType="Required", direction="Input")
        clean_method.filter.list = [
            "快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]
        clean_method.value = "快速（方法1）"

        make_gdb = arcpy.Parameter(
            displayName=_T("Also write File Geodatabase", "同时输出 File Geodatabase"), name="make_gdb",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        make_gdb.value = False

        symbology = arcpy.Parameter(
            displayName=_T("Symbolize by CVAR", "自动按 CVAR 符号化"), name="symbology",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        symbology.value = True

        map_output = arcpy.Parameter(
            displayName=_T("Add to current map", "加载到当前地图"), name="map_output",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        map_output.value = True

        export_formats = arcpy.Parameter(
            displayName=_T("Extra export formats", "附加导出格式"), name="export_formats",
            datatype="GPString", parameterType="Optional", direction="Input",
            multiValue=True)
        export_formats.filter.list = ["Shapefile", "GeoJSON", "CSV"]
        export_formats.value = ["CSV", "GeoJSON"]

        make_bundle = arcpy.Parameter(
            displayName=_T("Create ZIP result bundle", "生成成果包 ZIP"), name="make_bundle",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        make_bundle.value = True

        overwrite = arcpy.Parameter(
            displayName=_T("Overwrite existing outputs", "覆盖已存在的输出"), name="overwrite",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        overwrite.value = True

        dem_folder = arcpy.Parameter(
            displayName=_T("Choice 2: ESRI Grid folder (contains hdr.adf; choose one only)",
                           "方式 2：ESRI Grid 文件夹（含 hdr.adf；与方式 1 二选一）"),
            name="dem_folder", datatype="DEFolder",
            parameterType="Optional", direction="Input")

        cpu_threads = arcpy.Parameter(
            displayName=_T("CPU threads (0=auto/default; for GRASS modules that support OpenMP)",
                           "CPU 线程数（0=自动/默认；用于支持 OpenMP 的 GRASS 模块）"),
            name="cpu_threads", datatype="GPLong",
            parameterType="Optional", direction="Input")
        cpu_threads.value = 0

        tiled_mode = arcpy.Parameter(
            displayName=_T("Enable tiled parallel mode (experimental; warns at run)",
                           "启用分块并行（实验性，选中时警告）"),
            name="tiled_mode", datatype="GPBoolean",
            parameterType="Optional", direction="Input")
        tiled_mode.value = False
        tiled_processes = arcpy.Parameter(
            displayName=_T("Tiled parallel processes (1-16)", "分块并行进程数（1–16）"),
            name="tiled_processes", datatype="GPLong",
            parameterType="Optional", direction="Input")
        tiled_processes.value = 4
        tiled_tile_size = arcpy.Parameter(
            displayName=_T("Tiled mode: tile size (pixels)", "分块模式：分块大小（像元）"),
            name="tiled_tile_size", datatype="GPLong",
            parameterType="Optional", direction="Input")
        tiled_tile_size.value = 2048
        tiled_overlap = arcpy.Parameter(
            displayName=_T("Tiled mode: overlap (pixels)", "分块模式：overlap（像元）"),
            name="tiled_overlap", datatype="GPLong",
            parameterType="Optional", direction="Input")
        tiled_overlap.value = 256

        return [dem, dem_folder, cpu_threads, out_gpkg, grass_bat, epsg,
                preset, thresh, areamin, areamax, cvmin, rf, maxiteration,
                convergence, sfd, cleansize, clean_method, make_gdb, symbology,
                map_output, export_formats, make_bundle, overwrite,
                tiled_mode, tiled_processes, tiled_tile_size, tiled_overlap]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        # The file and the Grid folder are two mutually exclusive ways to
        # select the same DEM. Keep the most recently edited one.
        if parameters[0].altered and parameters[0].value:
            parameters[1].value = None
        elif parameters[1].altered and parameters[1].value:
            parameters[0].value = None

        if not parameters[4].altered:
            parameters[4].value = default_grass()

        # DEM 已有 EPSG 时自动填入，但仍允许手动覆盖。
        dem_value = parameters[0].valueAsText or parameters[1].valueAsText
        if dem_value and not parameters[5].altered:
            try:
                dem_path = _normalize_dem_path(dem_value)
                sr = arcpy.Describe(dem_path).spatialReference
                if sr and sr.factoryCode:
                    parameters[5].value = int(sr.factoryCode)
            except Exception:
                pass

        preset = parameters[6].valueAsText or "自定义"
        if preset != self._last_preset:
            self._last_preset = preset
            values = PRESETS.get(preset)
            if values:
                parameters[7].value = values["thresh"]
                parameters[8].value = values["areamin"]
                parameters[9].value = None
                parameters[10].value = values["cvmin"]
                parameters[11].value = values["rf"]
                parameters[12].value = values["maxiteration"]
                parameters[13].value = values["convergence"]
                parameters[15].value = values["cleansize"]
        if parameters[18].value and parameters[19].value and not parameters[17].value:
            parameters[17].value = True
        tiled = bool(parameters[23].value)
        for index in (24, 25, 26):
            parameters[index].enabled = tiled
        return

    def updateMessages(self, parameters):
        def err(index, message):
            if message:
                parameters[index].setErrorMessage(message)
            else:
                parameters[index].clearMessage()

        for i in range(len(parameters)):
            parameters[i].clearMessage()

        dem = parameters[0].valueAsText
        dem_folder = parameters[1].valueAsText
        cpu_threads = parameters[2].value
        out_gpkg = parameters[3].valueAsText
        grass_bat = parameters[4].valueAsText
        epsg = parameters[5].value
        thresh = parameters[7].value
        areamin = parameters[8].value
        areamax = parameters[9].value
        cvmin = parameters[10].value
        rf = parameters[11].value
        maxiteration = parameters[12].value
        convergence = parameters[13].value
        cleansize = parameters[15].value
        clean_method = parameters[16].valueAsText

        if dem and dem_folder:
            err(0, "方式 1（DEM 文件）和方式 2（ESRI Grid 文件夹）只能二选一")
        if dem and not os.path.exists(dem):
            err(0, "方式 1 的 DEM 文件不存在")
        if not dem and not dem_folder:
            err(0, "请选择方式 1：DEM 文件，或方式 2：包含 hdr.adf 的 ESRI Grid 文件夹")
        if cpu_threads is not None and int(cpu_threads) not in (0,) and not (1 <= int(cpu_threads) <= 64):
            err(2, "CPU 线程数必须为 0（自动）或 1–64")
        if out_gpkg:
            if not out_gpkg.lower().endswith(".gpkg"):
                err(3, "输出必须是 .gpkg 文件")
            out_dir = os.path.dirname(os.path.abspath(out_gpkg))
            if out_dir and not os.path.isdir(out_dir):
                err(3, "输出目录不存在")
        if grass_bat and not os.path.exists(grass_bat):
            err(4, "grass85.bat 不存在")
        if epsg is not None and int(epsg) <= 0:
            err(5, "EPSG 必须是正整数")
        if thresh is not None and float(thresh) <= 0:
            err(7, "thresh 必须大于 0")
        if areamin is not None and float(areamin) <= 0:
            err(8, "areamin 必须大于 0")
        if areamax is not None and float(areamax) <= 0:
            err(9, "areamax 必须大于 0")
        if areamin is not None and areamax is not None and float(areamax) <= float(areamin):
            err(9, "areamax 必须大于 areamin")
        if cvmin is not None and not (0.0 <= float(cvmin) <= 1.0):
            err(10, "cvmin 必须在 0–1 之间")
        if rf is not None and int(rf) < 1:
            err(11, "rf 必须 ≥ 1")
        if maxiteration is not None and int(maxiteration) < 1:
            err(12, "maxiteration 必须 ≥ 1")
        if convergence is not None and not (1 <= int(convergence) <= 10):
            err(13, "convergence 必须在 1–10 之间")
        if cleansize is not None and float(cleansize) < 0:
            err(15, "cleansize 不能为负数")
        if clean_method and clean_method not in [
                "快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]:
            err(16, "未知的 clean method")
        tiled_mode = bool(parameters[23].value)
        if tiled_mode:
            parameters[23].setWarningMessage(
                "实验性功能：分块接缝可能改变斜坡单元，请先用单进程结果比较。")
            try:
                procs = int(parameters[24].value)
                tile = int(parameters[25].value)
                overlap = int(parameters[26].value)
                if not 1 <= procs <= 16:
                    err(24, "分块并行进程数必须为 1–16")
                if tile < 512:
                    err(25, "分块大小建议 ≥ 512 像元")
                if overlap < 0 or overlap >= tile:
                    err(26, "overlap 必须 ≥0 且小于分块大小")
            except Exception:
                pass
        return

    def _apply_symbology(self, aprx, layer):
        """按 CVAR（缺失时 AREA_M2）应用分级色彩。"""
        if layer is None:
            return
        try:
            fields = [f.name for f in arcpy.ListFields(layer)]
            field = None
            for candidate in ("CVAR", "CVAR_AVG", "CVAR_AVERAGE", "AREA_M2"):
                if candidate in fields:
                    field = candidate
                    break
            if not field:
                return
            sym = layer.symbology
            sym.updateRenderer("GraduatedColorsRenderer")
            renderer = sym.renderer
            renderer.classificationField = field
            renderer.breakCount = 5
            renderer.classificationMethod = "NaturalBreaks"
            ramps = aprx.listColorRamps("Yellow-Green (5 Classes)")
            if ramps:
                renderer.colorRamp = ramps[0]
            layer.symbology = sym
            arcpy.AddMessage("已应用符号化: " + field)
            try:
                aprx.save()
            except Exception:
                pass
        except Exception as exc:
            arcpy.AddWarning(f"符号化失败，已保留默认样式: {exc}")

    def _validate_dem(self, dem):
        """检查投影坐标系、单位、Nodata 和异常高程。"""
        desc = arcpy.Describe(dem)
        sr = desc.spatialReference
        if not sr or sr.type != "Projected":
            raise arcpy.ExecuteError(
                "DEM 必须是投影坐标系（Projected），当前不是。"
                "请先投影到米制坐标系，例如 EPSG:32648。")
        meters_per_unit = getattr(sr, "metersPerUnit", None)
        if meters_per_unit is not None and abs(float(meters_per_unit) - 1.0) > 0.01:
            raise arcpy.ExecuteError(
                f"DEM 线性单位不是米（metersPerUnit={meters_per_unit}），"
                "面积阈值 m² 会失真。请先转换为米制投影坐标系。")

        raster = arcpy.Raster(dem)
        nodata = raster.noDataValue
        cell_w = raster.meanCellWidth
        cell_h = raster.meanCellHeight
        if nodata is not None:
            arcpy.AddWarning(f"DEM 带 Nodata 值 {nodata}，GRASS 将按 Nodata 处理。")
        del raster
        try:
            minv = float(arcpy.GetRasterProperties_management(dem, "MINIMUM").getOutput(0))
            maxv = float(arcpy.GetRasterProperties_management(dem, "MAXIMUM").getOutput(0))
        except Exception:
            try:
                arcpy.CalculateStatistics_management(dem)
                minv = float(arcpy.GetRasterProperties_management(dem, "MINIMUM").getOutput(0))
                maxv = float(arcpy.GetRasterProperties_management(dem, "MAXIMUM").getOutput(0))
            except Exception as exc:
                # 统计创建失败时，用左下角最多 2000×2000 的抽样做兜底检查。
                try:
                    import numpy as np
                    ext = desc.extent
                    ncols = min(2000, max(1, int(ext.width / cell_w)))
                    nrows = min(2000, max(1, int(ext.height / cell_h)))
                    arr = arcpy.RasterToNumPyArray(
                        dem, (ext.XMin, ext.YMin), ncols, nrows).astype(float)
                    arr = arr.ravel()
                    if nodata is not None:
                        arr = arr[arr != float(nodata)]
                    arr = arr[np.isfinite(arr)]
                    if arr.size == 0:
                        raise ValueError("抽样没有有效像元")
                    minv = float(arr.min())
                    maxv = float(arr.max())
                    arcpy.AddWarning(
                        f"无法创建 DEM 统计，已用 {ncols}×{nrows} 抽样检查: {exc}")
                except Exception as exc2:
                    arcpy.AddWarning(
                        f"无法读取 DEM 最小/最大值，跳过异常值检查: {exc2}")
                    return
        if maxv >= 60000 or minv <= -9999:
            arcpy.AddWarning(
                f"DEM 含疑似异常高程（min={minv}, max={maxv}），"
                "GRASS 阶段会自动把 65535/-9999 掩膜为 Nodata。")
        if maxv <= minv:
            raise arcpy.ExecuteError("DEM 最大/最小值异常，无法运行。")
        arcpy.AddMessage(f"DEM 检查通过: min={minv:.2f}, max={maxv:.2f}, "
                         f"cell={cell_w:.3f}×{cell_h:.3f}")

    def _validate_params(self, thresh, areamin, areamax, cvmin, rf,
                         maxiteration, convergence, cleansize):
        if thresh <= 0:
            raise arcpy.ExecuteError("thresh 必须大于 0")
        if areamin <= 0:
            raise arcpy.ExecuteError("areamin 必须大于 0")
        if areamax is not None and areamax <= areamin:
            raise arcpy.ExecuteError("areamax 必须大于 areamin")
        if not (0.0 <= cvmin <= 1.0):
            raise arcpy.ExecuteError("cvmin 必须在 0–1 之间")
        if rf < 1:
            raise arcpy.ExecuteError("rf 必须 ≥ 1")
        if maxiteration < 1:
            raise arcpy.ExecuteError("maxiteration 必须 ≥ 1")
        if not (1 <= convergence <= 10):
            raise arcpy.ExecuteError("convergence 必须在 1–10 之间")
        if cleansize < 0:
            raise arcpy.ExecuteError("cleansize 不能为负数")

    def _run_tiled(self, dem, out_gpkg, grass_bat, processes, tile_size,
                   overlap, thresh, areamin, areamax, cvmin, rf,
                   maxiteration, convergence, sfd, cleansize, clean_method,
                   cpu_threads, log_path):
        """Run the tiled/parallel core, streaming its output into Pro."""
        temp = tempfile.mkdtemp(prefix="slu_tiled_main_")
        try:
            actual_dem = dem
            if os.path.splitext(dem.lower())[1] not in (".tif", ".tiff"):
                actual_dem = os.path.join(temp, "dem.tif")
                arcpy.AddMessage("转换为临时 GeoTIFF: " + actual_dem)
                arcpy.management.CopyRaster(dem, actual_dem)
            if os.path.exists(out_gpkg):
                os.remove(out_gpkg)
            cmd = [
                _python_executable(),
                os.path.join(HERE, "tiled_parallel_slope_units.py"),
                "--dem", actual_dem, "--out", out_gpkg,
                "--processes", str(processes),
                "--tile-size", str(tile_size),
                "--overlap", str(overlap),
                "--thresh", str(thresh),
                "--areamin", str(areamin),
                "--cvmin", str(cvmin),
                "--rf", str(rf),
                "--maxiteration", str(maxiteration),
                "--convergence", str(convergence),
                "--clean-method", clean_method,
                "--cleansize", str(cleansize),
                "--grass", grass_bat,
                "--threads", str(cpu_threads or 0),
            ]
            if areamax is not None:
                cmd += ["--areamax", str(areamax)]
            if sfd:
                cmd += ["--sfd"]
            with open(log_path, "a", encoding="utf-8") as log:
                log.write("COMMAND: " + " ".join(cmd) + "\n")
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1)
            output = []
            for raw in iter(proc.stdout.readline, ""):
                for line in raw.replace("\r", "\n").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    output.append(line)
                    if len(output) > 4000:
                        output = output[-4000:]
                    if line.count("%") < 2:
                        arcpy.AddMessage(line)
                    with open(log_path, "a", encoding="utf-8") as log:
                        log.write(line + "\n")
            if proc.wait() != 0:
                raise arcpy.ExecuteError(
                    "分块并行失败，详情见日志: " + log_path)
            if not os.path.exists(out_gpkg):
                raise arcpy.ExecuteError("分块并行未生成输出: " + out_gpkg)
            return {"clean_failed": False, "stdout": "\n".join(output)}
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    def execute(self, parameters, messages):
        arcpy.AddMessage("R.slopeunits {0} | Tools {1} | Python {2}".format(
            TOOL_VERSION, TOOLS_REVISION, sys.version.split()[0]))
        arcpy.AddMessage("System: {0} | logical CPUs: {1}".format(
            platform.platform(), os.cpu_count() or 1))
        arcpy.AddMessage(_T("Mode: single DEM; tiled parallel is optional; CPU threads: {0}",
                            "执行模式：单 DEM；分块并行可选；CPU 线程数：{0}")
                        .format(int(parameters[2].value or 0) or "auto"))
        dem = parameters[0].valueAsText
        dem_folder = parameters[1].valueAsText
        cpu_threads = int(parameters[2].value or 0)
        if not dem and dem_folder:
            dem = dem_folder
        if not dem:
            raise arcpy.ExecuteError(
                _T("Select a DEM file or an ESRI Grid folder containing hdr.adf.",
                   "请选择 DEM 文件，或选择包含 hdr.adf 的 ESRI Grid 文件夹。"))
        dem = _normalize_dem_path(dem)
        out_gpkg = parameters[3].valueAsText
        grass_bat = parameters[4].valueAsText or default_grass()
        epsg = int(parameters[5].value) if parameters[5].value else None
        thresh = float(parameters[7].value)
        areamin = float(parameters[8].value)
        areamax = float(parameters[9].value) if parameters[9].value else None
        cvmin = float(parameters[10].value)
        rf = int(parameters[11].value)
        maxiteration = int(parameters[12].value)
        convergence = int(parameters[13].value)
        sfd = bool(parameters[14].value)
        cleansize = int(parameters[15].value)
        clean_method = parameters[16].valueAsText or "快速（方法1）"
        make_gdb = bool(parameters[17].value)
        symbology = bool(parameters[18].value)
        map_output = bool(parameters[19].value)
        export_formats = list(parameters[20].values or [])
        make_bundle = bool(parameters[21].value)
        overwrite = bool(parameters[22].value)
        tiled_mode = bool(parameters[23].value)
        tiled_processes = int(parameters[24].value or 4)
        tiled_tile_size = int(parameters[25].value or 2048)
        tiled_overlap = int(parameters[26].value or 256)
        if tiled_mode:
            arcpy.AddWarning(
                "已启用“分块并行（实验性）”：分块接缝可能改变斜坡单元；"
                "运行后请用“比较斜坡单元（重合度）”与传统单进程结果比较。")
            if not 1 <= tiled_processes <= 16:
                raise arcpy.ExecuteError("分块并行进程数必须为 1–16")
            if tiled_tile_size < 512:
                raise arcpy.ExecuteError("分块大小建议 ≥ 512 像元")
            if tiled_overlap < 0 or tiled_overlap >= tiled_tile_size:
                raise arcpy.ExecuteError("overlap 必须 ≥0 且小于分块大小")
            arcpy.AddMessage(
                "分块并行: {0} processes, tile={1}, overlap={2}".format(
                    tiled_processes, tiled_tile_size, tiled_overlap))
        if symbology and not map_output:
            symbology = False
            arcpy.AddMessage("未选择加载到当前地图，自动符号化已跳过")
        if symbology and not make_gdb:
            make_gdb = True
            arcpy.AddMessage("自动符号化需要 GDB 图层，已同时生成 File Geodatabase")
        start_time = datetime.datetime.now()

        if not grass_bat or not os.path.exists(grass_bat):
            raise arcpy.ExecuteError(
                "找不到 GRASS grass85.bat。请确认安装器已安装 runtime，"
                "或在参数中手动选择 grass85.bat。")

        desc = arcpy.Describe(dem)
        sr = desc.spatialReference
        self._validate_dem(dem)
        self._validate_params(thresh, areamin, areamax, cvmin, rf,
                              maxiteration, convergence, cleansize)
        if clean_method not in [
                "快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]:
            raise arcpy.ExecuteError("未知的 clean method: " + str(clean_method))

        if epsg is None:
            epsg = int(sr.factoryCode) if sr and sr.factoryCode else 0
        if not epsg:
            raise arcpy.ExecuteError(
                "DEM 没有 EPSG 代号。请在“DEM EPSG”参数中填写投影坐标系 EPSG，"
                "例如 32648。")
        sr_epsg = int(sr.factoryCode) if sr and sr.factoryCode else 0
        if sr_epsg and int(epsg) != sr_epsg:
            raise arcpy.ExecuteError(
                f"DEM EPSG 与填写值不一致：DEM={sr_epsg}，输入={epsg}。"
                "请清空 DEM EPSG 参数或填写与 DEM 一致的 EPSG。")

        out_dir = os.path.dirname(os.path.abspath(out_gpkg))
        os.makedirs(out_dir, exist_ok=True)
        if not os.access(out_dir, os.W_OK):
            raise arcpy.ExecuteError(f"输出目录不可写: {out_dir}")
        if os.path.exists(out_gpkg):
            if not overwrite:
                raise arcpy.ExecuteError(
                    "输出文件已存在，且未勾选“覆盖已存在的输出”: " + out_gpkg)
            arcpy.AddWarning("输出文件已存在，将被覆盖。")

        log_path = os.path.join(
            tempfile.gettempdir(),
            "R_slopeunits_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            + "_" + str(os.getpid()) + ".log")

        arcpy.AddMessage(f"DEM: {dem}")
        arcpy.AddMessage(f"输出: {out_gpkg}")
        arcpy.AddMessage(f"GRASS: {grass_bat}")
        arcpy.AddMessage(f"EPSG: {epsg}")
        arcpy.AddMessage(f"日志: {log_path}")
        if make_gdb:
            arcpy.AddMessage("将同时输出 File Geodatabase。")

        def progress(line):
            line = line.replace("\r", "").strip()
            if not line:
                return
            # GRASS 的进度条是一行大量百分比；不要把整行塞进 Pro 消息窗。
            if line.count("%") >= 5:
                return
            arcpy.AddMessage(line)

        try:
            if tiled_mode:
                result = self._run_tiled(
                    dem=dem, out_gpkg=out_gpkg, grass_bat=grass_bat,
                    processes=tiled_processes, tile_size=tiled_tile_size,
                    overlap=tiled_overlap, thresh=thresh, areamin=areamin,
                    areamax=areamax, cvmin=cvmin, rf=rf,
                    maxiteration=maxiteration, convergence=convergence,
                    sfd=sfd, cleansize=cleansize,
                    clean_method=clean_method, cpu_threads=cpu_threads,
                    log_path=log_path)
            else:
                result = run(
                    dem=dem, out_gpkg=out_gpkg, thresh=thresh, areamin=areamin,
                    cvmin=cvmin, rf=rf, maxiteration=maxiteration, areamax=areamax,
                    convergence=convergence, sfd=sfd, cleansize=cleansize,
                    clean_method=clean_method,
                    grass_bat=grass_bat, epsg=epsg, log_path=log_path,
                    progress=progress, threads=cpu_threads)
        except Exception:
            arcpy.AddError("R.slopeunits 运行失败，详情见日志: " + log_path)
            raise

        if result.get("clean_failed"):
            arcpy.AddWarning("r.slopeunits.clean 失败，已输出 create 的原始斜坡单元。"
                             "请检查日志中的 clean 错误。")

        gdb_fc = None
        if make_gdb:
            try:
                gdb_path = os.path.splitext(out_gpkg)[0] + ".gdb"
                gdb_name = os.path.splitext(os.path.basename(gdb_path))[0]
                if arcpy.Exists(gdb_path):
                    arcpy.management.Delete(gdb_path)
                arcpy.management.CreateFileGDB(out_dir, gdb_name)
                src_layer = os.path.join(out_gpkg, "slope_units")
                if not arcpy.Exists(src_layer):
                    src_layer = out_gpkg
                gdb_fc = os.path.join(gdb_path, "slope_units")
                arcpy.management.CopyFeatures(src_layer, gdb_fc)
                arcpy.AddMessage("GDB: " + gdb_fc)
            except Exception as exc:
                gdb_fc = None
                arcpy.AddWarning(f"GDB 输出失败，GPKG 仍可用: {exc}")

        param_dict = {
            "thresh": thresh, "areamin": areamin, "areamax": areamax,
            "cvmin": cvmin, "rf": rf, "maxiteration": maxiteration,
            "convergence": convergence, "sfd": sfd, "cleansize": cleansize,
            "clean_method": clean_method, "make_gdb": make_gdb,
            "symbology": symbology, "map_output": map_output,
            "export_formats": export_formats, "make_bundle": make_bundle,
            "overwrite": overwrite, "tiled_mode": tiled_mode,
            "tiled_processes": tiled_processes if tiled_mode else None,
            "tiled_tile_size": tiled_tile_size if tiled_mode else None,
            "tiled_overlap": tiled_overlap if tiled_mode else None,
        }
        clean_failed = bool(result.get("clean_failed"))
        elapsed = (datetime.datetime.now() - start_time).total_seconds()
        quality = None
        try:
            quality = _quality_report(
                out_gpkg, dem, param_dict, clean_failed, elapsed, gdb_fc,
                grass_bat=grass_bat)
            arcpy.AddMessage("质量报告: " + quality["paths"]["html"])
            arcpy.AddMessage(
                f"质量摘要: 单元 {quality['feature_count']}，"
                f"面积均值 {quality['area_m2'].get('mean', 0):.2f} m²，"
                f"CVAR 均值 {quality['cvar'].get('mean', 0):.4f}，"
                f"评分 {quality.get('assessment', {}).get('score')} "
                f"({quality.get('assessment', {}).get('grade')})")
        except Exception as exc:
            arcpy.AddWarning(f"质量报告生成失败: {exc}")

        manifest = {
            "tool": "R.slopeunits",
            "version": TOOL_VERSION,
            "tools_revision": TOOLS_REVISION,
            "created": datetime.datetime.now().isoformat(timespec="seconds"),
            "dem": os.path.abspath(dem),
            "output": os.path.abspath(out_gpkg),
            "output_gdb": os.path.abspath(gdb_fc) if gdb_fc else None,
            "epsg": epsg,
            "grass_bat": grass_bat,
            "environment": _environment_info(grass_bat),
            "parameters": param_dict,
            "quality_report": quality["paths"] if quality else None,
            "log": log_path,
        }
        manifest_path = os.path.splitext(out_gpkg)[0] + "_run_manifest.json"
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        arcpy.AddMessage("参数清单: " + manifest_path)

        export_fc = os.path.join(out_gpkg, "slope_units")
        if not arcpy.Exists(export_fc):
            export_fc = out_gpkg
        bundle_path, exported = (None, [])
        if make_bundle or export_formats:
            bundle_path, exported = _export_deliverables(
                export_fc, out_gpkg, export_formats, quality, manifest_path,
                gdb_fc=gdb_fc, make_bundle=make_bundle)
        manifest["exports"] = exported
        manifest["bundle"] = bundle_path
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        if exported:
            arcpy.AddMessage("附加导出: " + ", ".join(exported))

        try:
            if not map_output:
                arcpy.AddMessage("已跳过加载到当前地图")
                aprx = None
            else:
                aprx = arcpy.mp.ArcGISProject("CURRENT")
            if aprx and aprx.activeMap:
                target = gdb_fc if gdb_fc else out_gpkg
                layer = None
                try:
                    layer = aprx.activeMap.addDataFromPath(target)
                except Exception:
                    if not gdb_fc:
                        layer = aprx.activeMap.addDataFromPath(
                            os.path.join(out_gpkg, "slope_units"))
                if symbology:
                    self._apply_symbology(aprx, layer)
                arcpy.AddMessage("已添加到当前地图")
        except Exception as exc:
            arcpy.AddWarning(f"结果已生成，但自动加载失败: {exc}")

        arcpy.AddMessage("完成: " + out_gpkg)


# ---------------------------------------------------------------------------
# 批量 / 参数扫描工具
# ---------------------------------------------------------------------------

def _load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(path, state):
    tmp = path + ".tmp"
    with _file_lock(path):
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def _run_slope_tool(template, values):
    params = template.getParameterInfo()
    for p in params:
        if p.name in values:
            p.value = values[p.name]
    template.execute(params, None)


def _normalize_dem_path(value):
    """ESRI Grid 的 .adf 是目录中的分块文件；统一转换为 Grid 目录。"""
    if value is None:
        return None
    path = os.path.abspath(str(value))
    if path.lower().endswith(".adf") and os.path.isfile(path):
        parent = os.path.dirname(path)
        if os.path.isfile(os.path.join(parent, "hdr.adf")):
            return parent
    if os.path.isdir(path):
        # Accept the Grid directory itself, its parent, or the "info" folder.
        candidates = [path]
        if os.path.basename(path).lower() == "info":
            candidates.insert(0, os.path.dirname(path))
        for parent in list(candidates):
            candidates.extend([
                os.path.join(parent, "dem"),
                os.path.join(parent, "高程"),
            ])
        for candidate in candidates:
            if os.path.isfile(os.path.join(candidate, "hdr.adf")):
                return candidate
        # A parent folder may contain one or more ESRI Grid subfolders.
        for parent in list(candidates):
            try:
                for entry in os.listdir(parent):
                    child = os.path.join(parent, entry)
                    if os.path.isdir(child) and os.path.isfile(
                            os.path.join(child, "hdr.adf")):
                        return child
            except OSError:
                pass
    return path


def _dem_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [_normalize_dem_path(v) for v in value.split(";") if v]
    try:
        return [_normalize_dem_path(str(v)) for v in value]
    except Exception:
        return []


def _safe_stem(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", stem).strip("_")
    return stem or "dem"


def _parallel_worker(task):
    """Run one full SlopeUnits task in a separate Pro Python process.

    ArcPy is not thread-safe, so threads only supervise child processes; each
    child owns its own ArcPy/GRASS process and temporary GRASS project.
    """
    task_path = None
    result_path = None
    try:
        fd, task_path = tempfile.mkstemp(prefix="bst_task_", suffix=".json")
        os.close(fd)
        fd, result_path = tempfile.mkstemp(prefix="bst_result_", suffix=".json")
        os.close(fd)
        payload = {
            "module": os.path.join(HERE, "BasinSlopeTools.pyt"),
            "values": task["values"],
        }
        with open(task_path, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            _python_executable(),
            os.path.join(HERE, "parallel_worker.py"),
            task_path,
            result_path,
        ]
        proc = subprocess.run(
            cmd, cwd=HERE, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", creationflags=creationflags)
        result = None
        try:
            with open(result_path, "r", encoding="utf-8") as stream:
                result = json.load(stream)
        except Exception:
            result = None
        if proc.returncode != 0 or not result or not result.get("ok"):
            detail = (result or {}).get("error") or proc.stderr or proc.stdout
            raise RuntimeError(
                "并行任务失败（exit {0}）: {1}".format(
                    proc.returncode, str(detail)[-4000:]))
        result["stdout_tail"] = proc.stdout[-2000:]
        return result
    finally:
        for path in (task_path, result_path):
            try:
                if path and os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass


def _parallel_submit(tasks, workers, on_done):
    """Execute independent tasks in a bounded pool of child processes."""
    if not tasks:
        return
    workers = max(1, min(int(workers), len(tasks), 8))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_parallel_worker, task): task for task in tasks}
        for future in as_completed(futures):
            task = futures[future]
            try:
                result = future.result()
                on_done(task, result, None)
            except Exception as exc:
                on_done(task, None, exc)


def _quality_metrics(out_gpkg):
    path = os.path.splitext(out_gpkg)[0] + "_quality_report.json"
    try:
        with open(path, "r", encoding="utf-8") as f:
            report = json.load(f)
        return {
            "units": report.get("feature_count"),
            "area_mean": (report.get("area_m2") or {}).get("mean"),
            "cvar_mean": (report.get("cvar") or {}).get("mean"),
            "compactness_mean": (report.get("compactness") or {}).get("mean"),
            "quality_score": (report.get("assessment") or {}).get("score"),
            "quality_grade": (report.get("assessment") or {}).get("grade"),
        }
    except Exception:
        return {
            "units": None, "area_mean": None, "cvar_mean": None,
            "compactness_mean": None, "quality_score": None, "quality_grade": None,
        }


def _write_summary(path, rows, fields):
    if not rows:
        return
    # Include optional score/shape columns without requiring every caller to
    # repeat the full header list.
    fields = list(fields)
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    try:
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    except Exception as exc:
        arcpy.AddWarning("写入汇总失败: " + str(exc))

def _parse_number_list(text, integer=False):
    values = []
    for raw in re.split(r"[,;\s]+", str(text or "").strip()):
        if not raw:
            continue
        try:
            values.append(int(raw) if integer else float(raw))
        except ValueError:
            raise arcpy.ExecuteError(f"无法解析数值: {raw}")
    return values


class BatchSlopeUnits(object):
    def __init__(self):
        self.label = _T("Batch generate slope units", "批量生成斜坡单元")
        self.description = _T("Run R.slopeunits for multiple DEMs; resumable.", "对多个 DEM 批量运行 R.slopeunits；支持断点续跑")
        self.canRunInBackground = False

    def getParameterInfo(self):
        dems = arcpy.Parameter(
            displayName=_T("Input DEMs (multi-select; ESRI Grid: hdr.adf)", "输入 DEM（多选；ESRI Grid 请选择 hdr.adf）"), name="dems", datatype="DEFile",
            parameterType="Required", direction="Input", multiValue=True)
        dems.filter.list = ["tif", "tiff", "img", "asc", "adf"]
        out_folder = arcpy.Parameter(
            displayName=_T("Output folder", "输出文件夹"), name="out_folder", datatype="DEFolder",
            parameterType="Required", direction="Input")
        grass_bat = arcpy.Parameter(
            displayName=_T("GRASS grass85.bat (optional)", "GRASS grass85.bat（可选）"), name="grass_bat",
            datatype="DEFile", parameterType="Optional", direction="Input")
        preset = arcpy.Parameter(
            displayName=_T("Parameter preset", "参数预设"), name="preset", datatype="GPString",
            parameterType="Required", direction="Input")
        preset.filter.list = ["13m / 2km²", "30m / 5km²", "快速预览"]
        preset.value = "13m / 2km²"
        clean_method = arcpy.Parameter(
            displayName=_T("Cleaning method", "清理方法"), name="clean_method", datatype="GPString",
            parameterType="Required", direction="Input")
        clean_method.filter.list = [
            "快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]
        clean_method.value = "快速（方法1）"
        make_gdb = arcpy.Parameter(
            displayName=_T("Also write File Geodatabase", "同时输出 File Geodatabase"), name="make_gdb",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        make_gdb.value = False
        symbology = arcpy.Parameter(
            displayName=_T("Symbolize automatically", "自动符号化"), name="symbology", datatype="GPBoolean",
            parameterType="Optional", direction="Input")
        symbology.value = False
        map_output = arcpy.Parameter(
            displayName=_T("Add to current map", "加载到当前地图"), name="map_output",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        map_output.value = False
        resume = arcpy.Parameter(
            displayName=_T("Resume (skip completed)", "断点续跑（跳过已完成）"), name="resume",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        resume.value = True
        parallel_workers = arcpy.Parameter(
            displayName=_T("Parallel workers (1=serial; 2-4 recommended)", "并行进程数（1=串行，推荐 2–4）"), name="parallel_workers",
            datatype="GPLong", parameterType="Optional", direction="Input")
        parallel_workers.value = 2
        return [dems, out_folder, grass_bat, preset, clean_method,
                make_gdb, symbology, map_output, resume, parallel_workers]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        if not parameters[2].altered:
            parameters[2].value = default_grass()
        if parameters[6].value and parameters[7].value and not parameters[5].value:
            parameters[5].value = True

    def updateMessages(self, parameters):
        if not parameters[0].values:
            parameters[0].setErrorMessage("至少选择一个 DEM")
        if not parameters[1].valueAsText:
            parameters[1].setErrorMessage("请选择输出文件夹")

    def execute(self, parameters, messages):
        dems = _dem_list(parameters[0].values)
        out_folder = parameters[1].valueAsText
        grass_bat = parameters[2].valueAsText or default_grass()
        preset = parameters[3].valueAsText or "13m / 2km²"
        clean_method = parameters[4].valueAsText or "快速（方法1）"
        make_gdb = bool(parameters[5].value)
        symbology = bool(parameters[6].value)
        map_output = bool(parameters[7].value)
        resume = bool(parameters[8].value)
        parallel_workers = int(parameters[9].value or 1)
        if not dems:
            raise arcpy.ExecuteError("没有输入 DEM")
        if parallel_workers < 1 or parallel_workers > 8:
            raise arcpy.ExecuteError("并行进程数必须在 1–8 之间")
        if preset not in PRESETS or PRESETS[preset] is None:
            raise arcpy.ExecuteError("批量工具只支持内置预设: " + preset)
        os.makedirs(out_folder, exist_ok=True)
        state_path = os.path.join(out_folder, ".r_slopeunits_batch_state.json")
        state = _load_state(state_path) if resume else {}
        arcpy.AddMessage("R.slopeunits {0} | Tools {1} | Python {2}".format(
            TOOL_VERSION, TOOLS_REVISION, sys.version.split()[0]))
        arcpy.AddMessage("System: {0} | logical CPUs: {1} | workers: {2}".format(
            platform.platform(), os.cpu_count() or 1, parallel_workers))
        values = dict(PRESETS[preset])
        template = SlopeUnits()
        errors = []
        if parallel_workers > 1:
            arcpy.AddMessage(
                _T("Parallel mode ON: {0} child processes; {1} DEM tasks",
                   "并行模式：已开启；{0} 个子进程；{1} 个 DEM 任务")
                .format(parallel_workers, len(dems)))
        else:
            arcpy.AddMessage(_T("Parallel mode OFF: serial execution",
                                "并行模式：关闭；串行执行"))
        used = set()
        summary_rows = []
        try:
            arcpy.SetProgressor("step", "批量生成斜坡单元", 0, len(dems), 1)
        except Exception:
            pass

        if parallel_workers > 1:
            tasks = []
            used = set()
            for dem in dems:
                stem = _safe_stem(dem)
                base = stem
                idx = 2
                while base.lower() in used:
                    base = f"{stem}_{idx}"
                    idx += 1
                used.add(base.lower())
                out = os.path.join(out_folder, base + "_slopeunits.gpkg")
                task_id = os.path.abspath(dem) + "|" + os.path.abspath(out)
                manifest = os.path.splitext(out)[0] + "_run_manifest.json"
                if resume and state.get(task_id, {}).get("status") == "done" \
                        and os.path.exists(out) and os.path.exists(manifest):
                    m = _quality_metrics(out)
                    summary_rows.append({
                        "dem": dem, "output": out, "status": "skipped",
                        "units": m["units"], "area_mean": m["area_mean"],
                        "cvar_mean": m["cvar_mean"],
                        "quality_score": m["quality_score"],
                        "quality_grade": m["quality_grade"]})
                    continue
                tasks.append({
                    "dem": dem, "out": out, "task_id": task_id,
                    "values": {
                        "dem": dem, "out_gpkg": out, "grass_bat": grass_bat,
                        "epsg": None, "preset": "自定义",
                        "thresh": values["thresh"], "areamin": values["areamin"],
                        "areamax": None, "cvmin": values["cvmin"],
                        "rf": values["rf"], "maxiteration": values["maxiteration"],
                        "convergence": values["convergence"], "sfd": False,
                        "cleansize": values["cleansize"],
                        "clean_method": clean_method, "make_gdb": make_gdb,
                        "symbology": False, "map_output": False,
                        "export_formats": ["CSV", "GeoJSON"],
                        "make_bundle": True, "overwrite": True,
                    },
                })
            if symbology or map_output:
                arcpy.AddWarning(
                    "并行模式下不执行 Pro 地图符号化/加载；每个子进程没有当前地图。")
            completed = 0

            def on_done(task, result, error):
                nonlocal completed
                completed += 1
                try:
                    arcpy.SetProgressorPosition(completed)
                except Exception:
                    pass
                if error is not None:
                    errors.append(f"{task['dem']}: {error}")
                    summary_rows.append({
                        "dem": task["dem"], "output": task["out"],
                        "status": "failed", "units": None, "area_mean": None,
                        "cvar_mean": None, "quality_score": None,
                        "quality_grade": None})
                    state[task["task_id"]] = {
                        "status": "failed", "output": task["out"],
                        "error": str(error),
                        "time": datetime.datetime.now().isoformat(timespec="seconds")}
                else:
                    state[task["task_id"]] = {
                        "status": "done", "output": task["out"],
                        "time": datetime.datetime.now().isoformat(timespec="seconds")}
                    m = _quality_metrics(task["out"])
                    summary_rows.append({
                        "dem": task["dem"], "output": task["out"],
                        "status": "done", "units": m["units"],
                        "area_mean": m["area_mean"], "cvar_mean": m["cvar_mean"],
                        "quality_score": m["quality_score"],
                        "quality_grade": m["quality_grade"]})
                _save_state(state_path, state)
                _write_summary(
                    os.path.join(out_folder, "batch_summary.csv"), summary_rows,
                    ["dem", "output", "status", "units", "area_mean", "cvar_mean"])

            _parallel_submit(tasks, parallel_workers, on_done)
            _write_summary(
                os.path.join(out_folder, "batch_summary.csv"), summary_rows,
                ["dem", "output", "status", "units", "area_mean", "cvar_mean"])
            try:
                arcpy.ResetProgressor()
            except Exception:
                pass
            if errors:
                raise arcpy.ExecuteError(
                    "批量完成但有 {} 个失败；可再次运行断点续跑".format(len(errors)))
            arcpy.AddMessage(
                "批量完成: {0} 个 DEM（并行 {1} 进程）".format(
                    len(dems), parallel_workers))
            return

        for task_index, dem in enumerate(dems, 1):
            try:
                arcpy.SetProgressorPosition(task_index)
                arcpy.SetProgressorLabel("批量任务 {0}/{1}: {2}".format(
                    task_index, len(dems), os.path.basename(dem)))
            except Exception:
                pass
            stem = _safe_stem(dem)
            base = stem
            idx = 2
            while base.lower() in used:
                base = f"{stem}_{idx}"
                idx += 1
            used.add(base.lower())
            out = os.path.join(out_folder, base + "_slopeunits.gpkg")
            task_id = os.path.abspath(dem) + "|" + os.path.abspath(out)
            manifest = os.path.splitext(out)[0] + "_run_manifest.json"
            if resume and state.get(task_id, {}).get("status") == "done" \
                    and os.path.exists(out) and os.path.exists(manifest):
                arcpy.AddMessage("跳过已完成: " + dem)
                m = _quality_metrics(out)
                summary_rows.append({
                    "dem": dem, "output": out, "status": "skipped",
                    "units": m["units"], "area_mean": m["area_mean"],
                    "cvar_mean": m["cvar_mean"], "quality_score": m["quality_score"], "quality_grade": m["quality_grade"]})
                _write_summary(
                    os.path.join(out_folder, "batch_summary.csv"), summary_rows,
                    ["dem", "output", "status", "units", "area_mean", "cvar_mean"])
                continue
            arcpy.AddMessage(f"开始批量任务: {os.path.basename(dem)}")
            try:
                _run_slope_tool(template, {
                    "dem": dem, "out_gpkg": out, "grass_bat": grass_bat,
                    "epsg": None, "preset": "自定义",
                    "thresh": values["thresh"], "areamin": values["areamin"],
                    "areamax": None, "cvmin": values["cvmin"],
                    "rf": values["rf"], "maxiteration": values["maxiteration"],
                    "convergence": values["convergence"], "sfd": False,
                    "cleansize": values["cleansize"],
                    "clean_method": clean_method, "make_gdb": make_gdb,
                    "symbology": symbology, "map_output": map_output,
                })
                state[task_id] = {
                    "status": "done", "output": out,
                    "time": datetime.datetime.now().isoformat(timespec="seconds")}
                _save_state(state_path, state)
                m = _quality_metrics(out)
                summary_rows.append({
                    "dem": dem, "output": out, "status": "done",
                    "units": m["units"], "area_mean": m["area_mean"],
                    "cvar_mean": m["cvar_mean"], "quality_score": m["quality_score"], "quality_grade": m["quality_grade"]})
                _write_summary(
                    os.path.join(out_folder, "batch_summary.csv"), summary_rows,
                    ["dem", "output", "status", "units", "area_mean", "cvar_mean"])
            except Exception as exc:
                errors.append(f"{dem}: {exc}")
                state[task_id] = {
                    "status": "failed", "output": out, "error": str(exc),
                    "time": datetime.datetime.now().isoformat(timespec="seconds")}
                _save_state(state_path, state)
                summary_rows.append({
                    "dem": dem, "output": out, "status": "failed",
                    "units": None, "area_mean": None, "cvar_mean": None, "quality_score": None, "quality_grade": None})
                _write_summary(
                    os.path.join(out_folder, "batch_summary.csv"), summary_rows,
                    ["dem", "output", "status", "units", "area_mean", "cvar_mean"])
                arcpy.AddError("批量任务失败: " + str(exc))
        _write_summary(
            os.path.join(out_folder, "batch_summary.csv"), summary_rows,
            ["dem", "output", "status", "units", "area_mean", "cvar_mean"])
        try:
            arcpy.ResetProgressor()
        except Exception:
            pass
        if errors:
            raise arcpy.ExecuteError("批量完成但有 {} 个失败；可再次运行断点续跑".format(len(errors)))
        arcpy.AddMessage("批量完成: " + str(len(dems)) + " 个 DEM")


class SweepSlopeUnits(object):
    def __init__(self):
        self.label = _T("Parameter sweep for slope units", "参数扫描生成斜坡单元")
        self.description = _T("Scan threshold/area/CVAR/iteration combinations; resumable.", "对阈值/面积/CVAR/迭代次数组合扫描；支持断点续跑")
        self.canRunInBackground = False

    def getParameterInfo(self):
        dem = arcpy.Parameter(
            displayName=_T("Input DEM file (raster or hdr.adf)", "输入 DEM 文件（栅格文件或 hdr.adf）"), name="dem", datatype="DEFile",
            parameterType="Required", direction="Input")
        dem.filter.list = ["tif", "tiff", "img", "asc", "adf"]
        out_folder = arcpy.Parameter(
            displayName=_T("Output folder", "输出文件夹"), name="out_folder", datatype="DEFolder",
            parameterType="Required", direction="Input")
        grass_bat = arcpy.Parameter(
            displayName=_T("GRASS grass85.bat (optional)", "GRASS grass85.bat（可选）"), name="grass_bat",
            datatype="DEFile", parameterType="Optional", direction="Input")
        thresh_list = arcpy.Parameter(
            displayName=_T("thresh list (comma-separated)", "阈值 thresh 列表（逗号分隔）"), name="thresh_list",
            datatype="GPString", parameterType="Required", direction="Input")
        thresh_list.value = "250000,500000"
        areamin_list = arcpy.Parameter(
            displayName=_T("areamin list", "最小面积 areamin 列表"), name="areamin_list",
            datatype="GPString", parameterType="Required", direction="Input")
        areamin_list.value = "200000,500000"
        cvmin_list = arcpy.Parameter(
            displayName=_T("cvmin list", "CVAR 阈值 cvmin 列表"), name="cvmin_list",
            datatype="GPString", parameterType="Required", direction="Input")
        cvmin_list.value = "0.20,0.25"
        maxiteration_list = arcpy.Parameter(
            displayName=_T("maxiteration list", "最大迭代次数列表"), name="maxiteration_list",
            datatype="GPString", parameterType="Required", direction="Input")
        maxiteration_list.value = "50"
        clean_method = arcpy.Parameter(
            displayName=_T("Cleaning method", "清理方法"), name="clean_method", datatype="GPString",
            parameterType="Required", direction="Input")
        clean_method.filter.list = [
            "快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]
        clean_method.value = "快速（方法1）"
        make_gdb = arcpy.Parameter(
            displayName=_T("Also write File Geodatabase", "同时输出 File Geodatabase"), name="make_gdb",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        make_gdb.value = False
        symbology = arcpy.Parameter(
            displayName=_T("Symbolize automatically", "自动符号化"), name="symbology", datatype="GPBoolean",
            parameterType="Optional", direction="Input")
        symbology.value = False
        map_output = arcpy.Parameter(
            displayName=_T("Add to current map", "加载到当前地图"), name="map_output",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        map_output.value = False
        resume = arcpy.Parameter(
            displayName=_T("Resume (skip completed)", "断点续跑（跳过已完成）"), name="resume",
            datatype="GPBoolean", parameterType="Optional", direction="Input")
        resume.value = True
        parallel_workers = arcpy.Parameter(
            displayName=_T("Parallel workers (1=serial; 2-4 recommended)", "并行进程数（1=串行，推荐 2–4）"), name="parallel_workers",
            datatype="GPLong", parameterType="Optional", direction="Input")
        parallel_workers.value = 2
        return [dem, out_folder, grass_bat, thresh_list, areamin_list,
                cvmin_list, maxiteration_list, clean_method, make_gdb,
                symbology, map_output, resume, parallel_workers]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        if not parameters[2].altered:
            parameters[2].value = default_grass()
        if parameters[9].value and parameters[10].value and not parameters[8].value:
            parameters[8].value = True

    def updateMessages(self, parameters):
        if not parameters[0].valueAsText:
            parameters[0].setErrorMessage("请选择 DEM")
        if not parameters[1].valueAsText:
            parameters[1].setErrorMessage("请选择输出文件夹")
        try:
            count = 1
            for idx in (3, 4, 5, 6):
                count *= len(_parse_number_list(parameters[idx].valueAsText, idx == 6))
            parameters[0].setWarningMessage(f"将运行 {count} 个参数组合")
        except Exception:
            pass

    def execute(self, parameters, messages):
        dem = _normalize_dem_path(parameters[0].valueAsText)
        out_folder = parameters[1].valueAsText
        grass_bat = parameters[2].valueAsText or default_grass()
        thresh_vals = _parse_number_list(parameters[3].valueAsText)
        areamin_vals = _parse_number_list(parameters[4].valueAsText)
        cvmin_vals = _parse_number_list(parameters[5].valueAsText)
        iter_vals = _parse_number_list(parameters[6].valueAsText, integer=True)
        clean_method = parameters[7].valueAsText or "快速（方法1）"
        make_gdb = bool(parameters[8].value)
        symbology = bool(parameters[9].value)
        map_output = bool(parameters[10].value)
        resume = bool(parameters[11].value)
        parallel_workers = int(parameters[12].value or 1)
        if not (thresh_vals and areamin_vals and cvmin_vals and iter_vals):
            raise arcpy.ExecuteError("参数扫描列表不能为空")
        if parallel_workers < 1 or parallel_workers > 8:
            raise arcpy.ExecuteError("并行进程数必须在 1–8 之间")
        os.makedirs(out_folder, exist_ok=True)
        state_path = os.path.join(out_folder, ".r_slopeunits_sweep_state.json")
        state = _load_state(state_path) if resume else {}
        arcpy.AddMessage("R.slopeunits {0} | Tools {1} | Python {2}".format(
            TOOL_VERSION, TOOLS_REVISION, sys.version.split()[0]))
        arcpy.AddMessage("System: {0} | logical CPUs: {1} | workers: {2}".format(
            platform.platform(), os.cpu_count() or 1, parallel_workers))
        template = SlopeUnits()
        errors = []
        summary_rows = []
        if parallel_workers > 1:
            arcpy.AddMessage(
                _T("Parallel mode ON: {0} child processes",
                   "并行模式：已开启；{0} 个子进程").format(parallel_workers))
        else:
            arcpy.AddMessage(_T("Parallel mode OFF: serial execution",
                                "并行模式：关闭；串行执行"))
        combos = list(itertools.product(
            thresh_vals, areamin_vals, cvmin_vals, iter_vals))
        try:
            arcpy.SetProgressor("step", "参数扫描生成斜坡单元", 0, len(combos), 1)
        except Exception:
            pass

        if parallel_workers > 1:
            tasks = []
            for thresh, areamin, cvmin, maxiter in combos:
                tag = "t{}_a{}_c{}_i{}".format(
                    int(thresh), int(areamin),
                    str(cvmin).replace(".", "p"), int(maxiter))
                out = os.path.join(out_folder, tag + "_slopeunits.gpkg")
                task_id = os.path.abspath(dem) + "|" + os.path.abspath(out)
                manifest = os.path.splitext(out)[0] + "_run_manifest.json"
                if resume and state.get(task_id, {}).get("status") == "done" \
                        and os.path.exists(out) and os.path.exists(manifest):
                    m = _quality_metrics(out)
                    summary_rows.append({
                        "thresh": thresh, "areamin": areamin, "cvmin": cvmin,
                        "maxiteration": maxiter, "output": out,
                        "status": "skipped", "units": m["units"],
                        "area_mean": m["area_mean"], "cvar_mean": m["cvar_mean"],
                        "quality_score": m["quality_score"],
                        "quality_grade": m["quality_grade"]})
                    continue
                tasks.append({
                    "dem": dem, "out": out, "task_id": task_id, "tag": tag,
                    "thresh": thresh, "areamin": areamin, "cvmin": cvmin,
                    "maxiter": maxiter,
                    "values": {
                        "dem": dem, "out_gpkg": out, "grass_bat": grass_bat,
                        "epsg": None, "preset": "自定义",
                        "thresh": thresh, "areamin": areamin, "areamax": None,
                        "cvmin": cvmin, "rf": 2, "maxiteration": maxiter,
                        "convergence": 5, "sfd": False, "cleansize": 25000,
                        "clean_method": clean_method, "make_gdb": make_gdb,
                        "symbology": False, "map_output": False,
                        "export_formats": ["CSV", "GeoJSON"],
                        "make_bundle": True, "overwrite": True,
                    },
                })
            if symbology or map_output:
                arcpy.AddWarning(
                    "并行模式下不执行 Pro 地图符号化/加载；每个子进程没有当前地图。")
            completed = 0

            def on_done(task, result, error):
                nonlocal completed
                completed += 1
                try:
                    arcpy.SetProgressorPosition(completed)
                except Exception:
                    pass
                if error is not None:
                    errors.append(f"{task['tag']}: {error}")
                    summary_rows.append({
                        "thresh": task["thresh"], "areamin": task["areamin"],
                        "cvmin": task["cvmin"], "maxiteration": task["maxiter"],
                        "output": task["out"], "status": "failed",
                        "units": None, "area_mean": None, "cvar_mean": None,
                        "quality_score": None, "quality_grade": None})
                    state[task["task_id"]] = {
                        "status": "failed", "output": task["out"],
                        "error": str(error),
                        "time": datetime.datetime.now().isoformat(timespec="seconds")}
                else:
                    state[task["task_id"]] = {
                        "status": "done", "output": task["out"],
                        "time": datetime.datetime.now().isoformat(timespec="seconds")}
                    m = _quality_metrics(task["out"])
                    summary_rows.append({
                        "thresh": task["thresh"], "areamin": task["areamin"],
                        "cvmin": task["cvmin"], "maxiteration": task["maxiter"],
                        "output": task["out"], "status": "done",
                        "units": m["units"], "area_mean": m["area_mean"],
                        "cvar_mean": m["cvar_mean"],
                        "quality_score": m["quality_score"],
                        "quality_grade": m["quality_grade"]})
                _save_state(state_path, state)
                _write_summary(
                    os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
                    ["thresh", "areamin", "cvmin", "maxiteration", "output",
                     "status", "units", "area_mean", "cvar_mean"])

            _parallel_submit(tasks, parallel_workers, on_done)
            _write_summary(
                os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
                ["thresh", "areamin", "cvmin", "maxiteration", "output",
                 "status", "units", "area_mean", "cvar_mean"])
            try:
                arcpy.ResetProgressor()
            except Exception:
                pass
            if errors:
                raise arcpy.ExecuteError(
                    "参数扫描完成但有 {} 个失败；可再次运行断点续跑".format(len(errors)))
            arcpy.AddMessage(
                "参数扫描完成: {0} 个组合（并行 {1} 进程）".format(
                    len(combos), parallel_workers))
            return

        for task_index, (thresh, areamin, cvmin, maxiter) in enumerate(combos, 1):
            tag = "t{}_a{}_c{}_i{}".format(
                int(thresh), int(areamin),
                str(cvmin).replace(".", "p"), int(maxiter))
            try:
                arcpy.SetProgressorPosition(task_index)
                arcpy.SetProgressorLabel("参数组合 {0}/{1}: {2}".format(
                    task_index, len(combos), tag))
            except Exception:
                pass
            out = os.path.join(out_folder, tag + "_slopeunits.gpkg")
            task_id = os.path.abspath(dem) + "|" + os.path.abspath(out)
            manifest = os.path.splitext(out)[0] + "_run_manifest.json"
            if resume and state.get(task_id, {}).get("status") == "done" \
                    and os.path.exists(out) and os.path.exists(manifest):
                arcpy.AddMessage("跳过已完成: " + tag)
                m = _quality_metrics(out)
                summary_rows.append({
                    "thresh": thresh, "areamin": areamin, "cvmin": cvmin,
                    "maxiteration": maxiter, "output": out, "status": "skipped",
                    "units": m["units"], "area_mean": m["area_mean"],
                    "cvar_mean": m["cvar_mean"], "quality_score": m["quality_score"], "quality_grade": m["quality_grade"]})
                _write_summary(
                    os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
                    ["thresh", "areamin", "cvmin", "maxiteration", "output",
                     "status", "units", "area_mean", "cvar_mean"])
                continue
            arcpy.AddMessage("开始参数组合: " + tag)
            try:
                _run_slope_tool(template, {
                    "dem": dem, "out_gpkg": out, "grass_bat": grass_bat,
                    "epsg": None, "preset": "自定义",
                    "thresh": thresh, "areamin": areamin, "areamax": None,
                    "cvmin": cvmin, "rf": 2, "maxiteration": maxiter,
                    "convergence": 5, "sfd": False, "cleansize": 25000,
                    "clean_method": clean_method, "make_gdb": make_gdb,
                    "symbology": symbology, "map_output": map_output,
                })
                state[task_id] = {
                    "status": "done", "output": out,
                    "time": datetime.datetime.now().isoformat(timespec="seconds")}
                _save_state(state_path, state)
                m = _quality_metrics(out)
                summary_rows.append({
                    "thresh": thresh, "areamin": areamin, "cvmin": cvmin,
                    "maxiteration": maxiter, "output": out, "status": "done",
                    "units": m["units"], "area_mean": m["area_mean"],
                    "cvar_mean": m["cvar_mean"], "quality_score": m["quality_score"], "quality_grade": m["quality_grade"]})
                _write_summary(
                    os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
                    ["thresh", "areamin", "cvmin", "maxiteration", "output",
                     "status", "units", "area_mean", "cvar_mean"])
            except Exception as exc:
                errors.append(f"{tag}: {exc}")
                state[task_id] = {
                    "status": "failed", "output": out, "error": str(exc),
                    "time": datetime.datetime.now().isoformat(timespec="seconds")}
                _save_state(state_path, state)
                summary_rows.append({
                    "thresh": thresh, "areamin": areamin, "cvmin": cvmin,
                    "maxiteration": maxiter, "output": out, "status": "failed",
                    "units": None, "area_mean": None, "cvar_mean": None, "quality_score": None, "quality_grade": None})
                _write_summary(
                    os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
                    ["thresh", "areamin", "cvmin", "maxiteration", "output",
                     "status", "units", "area_mean", "cvar_mean"])
                arcpy.AddError("参数组合失败: " + str(exc))
        _write_summary(
            os.path.join(out_folder, "sweep_summary.csv"), summary_rows,
            ["thresh", "areamin", "cvmin", "maxiteration", "output", "status",
             "units", "area_mean", "cvar_mean"])
        try:
            arcpy.ResetProgressor()
        except Exception:
            pass
        if errors:
            raise arcpy.ExecuteError("参数扫描完成但有 {} 个失败；可再次运行断点续跑".format(len(errors)))
        arcpy.AddMessage("参数扫描完成: " + str(len(combos)) + " 个组合")


class TiledSlopeUnits(object):
    """Experimental single-DEM tiled/parallel slope units."""

    def __init__(self):
        self.label = _T("Tiled parallel slope units (experimental)",
                        "分块并行斜坡单元（实验）")
        self.description = _T(
            "Split one DEM into overlapping tiles, run one GRASS process per tile, "
            "clip to core tiles and merge. Compare with the single-process tool.",
            "将单个 DEM 切成带 overlap 的分块，每块独立 GRASS 进程运行，"
            "裁剪回核心块后合并；必须与传统单进程结果比较。")
        self.canRunInBackground = False

    def getParameterInfo(self):
        dem = arcpy.Parameter(
            displayName=_T("DEM file (GeoTIFF/IMG/ASC)", "DEM 文件（GeoTIFF/IMG/ASC）"),
            name="dem", datatype="DEFile", parameterType="Optional",
            direction="Input")
        dem.filter.list = ["tif", "tiff", "img", "asc"]
        dem_folder = arcpy.Parameter(
            displayName=_T("Or ESRI Grid folder (contains hdr.adf)",
                           "或 ESRI Grid 文件夹（含 hdr.adf）"),
            name="dem_folder", datatype="DEFolder", parameterType="Optional",
            direction="Input")
        out_gpkg = arcpy.Parameter(
            displayName=_T("Merged output GeoPackage", "合并输出 GeoPackage"),
            name="out_gpkg", datatype="DEFile", parameterType="Required",
            direction="Output")
        out_gpkg.filter.list = ["gpkg"]
        grass_bat = arcpy.Parameter(
            displayName=_T("GRASS grass85.bat (optional)", "GRASS grass85.bat（可选）"),
            name="grass_bat", datatype="DEFile", parameterType="Optional",
            direction="Input")
        grass_bat.filter.list = ["bat"]
        processes = arcpy.Parameter(
            displayName=_T("Parallel processes (1-16)", "并行进程数（1–16）"),
            name="processes", datatype="GPLong", parameterType="Required",
            direction="Input")
        processes.value = 4
        tile_size = arcpy.Parameter(
            displayName=_T("Tile size (pixels)", "分块大小（像元）"),
            name="tile_size", datatype="GPLong", parameterType="Required",
            direction="Input")
        tile_size.value = 2048
        overlap = arcpy.Parameter(
            displayName=_T("Tile overlap (pixels)", "分块 overlap（像元）"),
            name="overlap", datatype="GPLong", parameterType="Required",
            direction="Input")
        overlap.value = 256
        thresh = arcpy.Parameter(
            displayName=_T("Initial threshold thresh (m²)", "初始阈值 thresh (m²)"),
            name="thresh", datatype="GPDouble", parameterType="Required",
            direction="Input")
        thresh.value = 250000
        areamin = arcpy.Parameter(
            displayName=_T("Minimum area areamin (m²)", "最小面积 areamin (m²)"),
            name="areamin", datatype="GPDouble", parameterType="Required",
            direction="Input")
        areamin.value = 200000
        areamax = arcpy.Parameter(
            displayName=_T("Maximum area areamax (m², optional)", "最大面积 areamax (m²，可选)"),
            name="areamax", datatype="GPDouble", parameterType="Optional",
            direction="Input")
        cvmin = arcpy.Parameter(
            displayName=_T("Aspect circular variance cvmin (0-1)", "坡向圆方差阈值 cvmin (0-1)"),
            name="cvmin", datatype="GPDouble", parameterType="Required",
            direction="Input")
        cvmin.value = 0.25
        rf = arcpy.Parameter(
            displayName=_T("Threshold reduction factor rf", "阈值递减因子 rf"),
            name="rf", datatype="GPLong", parameterType="Required",
            direction="Input")
        rf.value = 2
        maxiteration = arcpy.Parameter(
            displayName=_T("Maximum iterations maxiteration", "最大迭代次数 maxiteration"),
            name="maxiteration", datatype="GPLong", parameterType="Required",
            direction="Input")
        maxiteration.value = 50
        convergence = arcpy.Parameter(
            displayName=_T("MFD convergence factor convergence (1-10)",
                           "MFD 收敛因子 convergence (1-10)"),
            name="convergence", datatype="GPLong", parameterType="Required",
            direction="Input")
        convergence.value = 5
        sfd = arcpy.Parameter(
            displayName=_T("Use SFD (D8); MFD is default", "使用 SFD (D8)，默认 MFD"),
            name="sfd", datatype="GPBoolean", parameterType="Optional",
            direction="Input")
        sfd.value = False
        cleansize = arcpy.Parameter(
            displayName=_T("Small-unit cleaning area cleansize (m²)",
                           "清理小单元面积 cleansize (m²)"),
            name="cleansize", datatype="GPLong", parameterType="Required",
            direction="Input")
        cleansize.value = 25000
        clean_method = arcpy.Parameter(
            displayName=_T("Cleaning method", "清理方法 clean method"),
            name="clean_method", datatype="GPString", parameterType="Required",
            direction="Input")
        clean_method.filter.list = ["快速（方法1）", "条纹清理（方法2）", "详细清理（方法3）"]
        clean_method.value = "快速（方法1）"
        map_output = arcpy.Parameter(
            displayName=_T("Add merged result to current map", "加载合并结果到当前地图"),
            name="map_output", datatype="GPBoolean", parameterType="Optional",
            direction="Input")
        map_output.value = True
        symbology = arcpy.Parameter(
            displayName=_T("Symbolize by CVAR", "自动按 CVAR 符号化"),
            name="symbology", datatype="GPBoolean", parameterType="Optional",
            direction="Input")
        symbology.value = True
        return [dem, dem_folder, out_gpkg, grass_bat, processes, tile_size,
                overlap, thresh, areamin, areamax, cvmin, rf, maxiteration,
                convergence, sfd, cleansize, clean_method, map_output, symbology]

    def isLicensed(self):
        return True

    def updateParameters(self, parameters):
        if parameters[0].altered and parameters[0].value:
            parameters[1].value = None
        elif parameters[1].altered and parameters[1].value:
            parameters[0].value = None
        if not parameters[3].altered:
            parameters[3].value = default_grass()

    def updateMessages(self, parameters):
        for p in parameters:
            p.clearMessage()
        if not parameters[0].value and not parameters[1].value:
            parameters[0].setErrorMessage("选择 DEM 文件或 ESRI Grid 文件夹")
        if parameters[0].value and parameters[1].value:
            parameters[0].setErrorMessage("DEM 文件和 ESRI Grid 文件夹只能二选一")
        try:
            procs = int(parameters[4].value)
            if not 1 <= procs <= 16:
                parameters[4].setErrorMessage("并行进程数必须为 1–16")
            tile = int(parameters[5].value)
            ov = int(parameters[6].value)
            if tile < 512:
                parameters[5].setErrorMessage("分块大小建议 >= 512")
            if ov < 0 or ov >= tile:
                parameters[6].setErrorMessage("overlap 必须 >=0 且小于 tile size")
        except Exception:
            pass

    def execute(self, parameters, messages):
        dem_file = parameters[0].valueAsText
        dem_folder = parameters[1].valueAsText
        dem = dem_file or dem_folder
        if not dem:
            raise arcpy.ExecuteError("请选择 DEM 文件或 ESRI Grid 文件夹")
        dem = _normalize_dem_path(dem)
        out_gpkg = parameters[2].valueAsText
        if not out_gpkg.lower().endswith(".gpkg"):
            raise arcpy.ExecuteError("输出必须是 .gpkg")
        grass = parameters[3].valueAsText or default_grass()
        processes = int(parameters[4].value)
        tile_size = int(parameters[5].value)
        overlap = int(parameters[6].value)
        thresh = float(parameters[7].value)
        areamin = float(parameters[8].value)
        areamax = float(parameters[9].value) if parameters[9].value else None
        cvmin = float(parameters[10].value)
        rf = int(parameters[11].value)
        maxiteration = int(parameters[12].value)
        convergence = int(parameters[13].value)
        sfd = bool(parameters[14].value)
        cleansize = int(parameters[15].value)
        clean_method = parameters[16].valueAsText or "快速（方法1）"
        map_output = bool(parameters[17].value)
        symbology = bool(parameters[18].value)

        temp = tempfile.mkdtemp(prefix="slu_tiled_ui_")
        try:
            dem_tif = os.path.join(temp, "dem.tif")
            if os.path.splitext(dem.lower())[1] in (".tif", ".tiff"):
                dem_tif = dem
            else:
                arcpy.AddMessage("转换为临时 GeoTIFF: " + dem_tif)
                arcpy.management.CopyRaster(dem, dem_tif)

            if os.path.exists(out_gpkg):
                os.remove(out_gpkg)
            cmd = [
                _python_executable(),
                os.path.join(HERE, "tiled_parallel_slope_units.py"),
                "--dem", dem_tif,
                "--out", out_gpkg,
                "--processes", str(processes),
                "--tile-size", str(tile_size),
                "--overlap", str(overlap),
                "--thresh", str(thresh),
                "--areamin", str(areamin),
                "--cvmin", str(cvmin),
                "--rf", str(rf),
                "--maxiteration", str(maxiteration),
                "--convergence", str(convergence),
                "--clean-method", clean_method,
                "--cleansize", str(cleansize),
                "--grass", grass,
            ]
            if areamax is not None:
                cmd += ["--areamax", str(areamax)]
            if sfd:
                cmd += ["--sfd"]
            arcpy.AddMessage("分块并行: {0} processes, tile={1}, overlap={2}".format(
                processes, tile_size, overlap))
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1)
            for raw in iter(proc.stdout.readline, ""):
                for line in raw.replace("\r", "\n").splitlines():
                    line = line.strip()
                    if not line or line.count("%") >= 2:
                        continue
                    arcpy.AddMessage(line)
            if proc.wait() != 0:
                raise arcpy.ExecuteError("分块并行失败，见上方日志")
            if not os.path.exists(out_gpkg):
                raise arcpy.ExecuteError("未生成合并结果: " + out_gpkg)
            arcpy.AddMessage("合并完成: " + out_gpkg)
            if map_output:
                try:
                    aprx = arcpy.mp.ArcGISProject("CURRENT")
                    if aprx and aprx.activeMap:
                        layer = aprx.activeMap.addDataFromPath(out_gpkg)
                        if symbology:
                            SlopeUnits()._apply_symbology(aprx, layer)
                except Exception as exc:
                    arcpy.AddWarning("结果已生成，但加载地图失败: " + str(exc))
        finally:
            shutil.rmtree(temp, ignore_errors=True)


class CompareSlopeUnits(object):
    def __init__(self):
        self.label = _T("Compare slope units (overlap)", "比较斜坡单元（重合度）")
        self.description = _T(
            "Compare a reference single-process slope-unit layer with a tiled/parallel candidate.",
            "比较传统单进程斜坡单元与分块并行结果的重合度、对象 F1 和边界 F1。")
        self.canRunInBackground = False

    def getParameterInfo(self):
        ref = arcpy.Parameter(
            displayName=_T("Reference GPKG (single process)", "参考 GPKG（单进程）"),
            name="reference", datatype="DEFile", parameterType="Required",
            direction="Input")
        ref.filter.list = ["gpkg"]
        cand = arcpy.Parameter(
            displayName=_T("Candidate GPKG (tiled/parallel)", "候选 GPKG（分块并行）"),
            name="candidate", datatype="DEFile", parameterType="Required",
            direction="Input")
        cand.filter.list = ["gpkg"]
        out_dir = arcpy.Parameter(
            displayName=_T("Output folder", "输出文件夹"), name="out_dir",
            datatype="DEFolder", parameterType="Required", direction="Output")
        cell = arcpy.Parameter(
            displayName=_T("Comparison cell size (m)", "比较像元大小（m）"),
            name="cell_size", datatype="GPDouble", parameterType="Required",
            direction="Input")
        cell.value = 10.0
        tolerances = arcpy.Parameter(
            displayName=_T("Boundary tolerances (cells, space separated)",
                           "边界容差（像元，空格分隔）"),
            name="tolerances", datatype="GPString", parameterType="Required",
            direction="Input")
        tolerances.value = "1 2 5"
        return [ref, cand, out_dir, cell, tolerances]

    def isLicensed(self):
        return True

    def execute(self, parameters, messages):
        ref = parameters[0].valueAsText
        cand = parameters[1].valueAsText
        out_dir = parameters[2].valueAsText
        cell = float(parameters[3].value)
        tol = str(parameters[4].value or "1 2 5").split()
        os.makedirs(out_dir, exist_ok=True)
        cmd = [_python_executable(), os.path.join(HERE, "compare_slope_units.py"),
               "--reference", ref, "--candidate", cand,
               "--out-dir", out_dir, "--cell-size", str(cell),
               "--tolerances"] + tol
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1)
        for raw in iter(proc.stdout.readline, ""):
            for line in raw.replace("\r", "\n").splitlines():
                if line.strip():
                    arcpy.AddMessage(line.strip())
        if proc.wait() != 0:
            raise arcpy.ExecuteError("重合度比较失败，见上方日志")
        arcpy.AddMessage("比较报告: " + os.path.join(out_dir, "compare_report.md"))

























