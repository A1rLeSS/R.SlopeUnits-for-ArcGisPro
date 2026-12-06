# -*- coding: utf-8 -*-
"""GRASS r.slopeunits 运行器（在 GRASS 会话内执行）。"""
import argparse
import os
import subprocess
import sys
import threading
import time
import grass.script as gs

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ADDONS = HERE


def run_addon(script, args, label="GRASS", heartbeat=60):
    """Run an addon while streaming its output to the GRASS parent.

    ArcGIS only sees the parent's stdout.  Capturing the clean/create child
    silently makes long runs look frozen, so stream every line instead.
    """
    env = os.environ.copy()
    env["GRASS_OVERWRITE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    cmd = [sys.executable, script] + args
    output = []
    stop = threading.Event()
    started = time.time()

    def hb():
        while not stop.wait(max(1, int(heartbeat))):
            print(
                f"[{label}] still running {int(time.time() - started)} s ...",
                flush=True,
            )

    thread = None
    if heartbeat and heartbeat > 0:
        thread = threading.Thread(target=hb, daemon=True)
        thread.start()

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        bufsize=1,
    )
    try:
        for raw in iter(proc.stdout.readline, ""):
            for line in raw.replace("\r", "\n").splitlines():
                line = line.strip()
                if not line:
                    continue
                output.append(line)
                if len(output) > 4000:
                    output = output[-4000:]
                print(line, flush=True)
        returncode = proc.wait()
    except BaseException:
        proc.kill()
        raise
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=2)

    stdout = "\n".join(output)
    if returncode != 0:
        raise RuntimeError(
            f"addon failed: {script}\nSTDOUT:\n{stdout[-3000:]}"
        )
    return stdout


def split_large_units(dem, final, areamin, areamax):
    """Split fallback cat=1 / oversized units with r.watershed.

    r.slopeunits.create fills DEM cells without a slope unit with category 1.
    On large flat/low-relief areas this becomes one giant polygon.  Keep normal
    slope units, but replace those cells with watershed sub-basins.
    """
    try:
        region = gs.region()
        cell_area = float(region["nsres"]) * float(region["ewres"])
        total_area = float(region["cells"]) * cell_area
        if areamax:
            limit_area = float(areamax)
        else:
            # cat=1 is always split; split other units only when they are
            # clearly oversized (>= 10 km² or 1% of the DEM).
            limit_area = max(float(areamin) * 50.0, total_area * 0.01)
        limit_cells = max(100, int(limit_area / max(cell_area, 1e-9)))

        gs.run_command("r.stats.zonal", base=final, cover=final,
                       method="count", output="su_cnt", overwrite=True)
        gs.mapcalc(
            "large_slu_mask = if($src == 1 || su_cnt > $limit, 1, null())",
            src=final, limit=limit_cells, overwrite=True)
        basin_threshold = max(100, int(float(areamin) / max(cell_area, 1e-9)))
        gs.run_command("r.watershed", elevation="dem",
                       threshold=str(basin_threshold), basin="fallback_basin",
                       overwrite=True)
        gs.mapcalc(
            "slu_split = if(isnull(large_slu_mask), $src, "
            "if(isnull(fallback_basin), $src, 1000000 + fallback_basin))",
            src=final, overwrite=True)
        print(
            "SPLIT_LARGE=OK limit_area_m2={:.1f} basin_threshold_cells={}".format(
                limit_area, basin_threshold), flush=True)
        return "slu_split"
    except Exception as exc:
        print("SPLIT_LARGE=FAILED: " + str(exc), flush=True)
        gs.message(f"large-unit watershed split failed: {exc}")
        return final


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dem", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--thresh", type=float, required=True)
    ap.add_argument("--areamin", type=float, required=True)
    ap.add_argument("--areamax", type=float, default=None)
    ap.add_argument("--cvmin", type=float, required=True)
    ap.add_argument("--rf", type=int, required=True)
    ap.add_argument("--maxiteration", type=int, required=True)
    ap.add_argument("--convergence", type=int, default=5)
    ap.add_argument("--sfd", action="store_true")
    ap.add_argument("--cleansize", type=float, default=25000)
    ap.add_argument("--clean-method", default="快速（方法1）")
    args = ap.parse_args()

    gs.run_command("r.in.gdal", input=args.dem, output="dem", overwrite=True)
    gs.run_command("g.region", raster="dem")
    # ESRI Grid / 常见 DEM 可能用 65535、-9999 表示空洞；统一掩膜后再计算。
    for sentinel in ("65535", "-9999"):
        try:
            gs.run_command("r.null", map="dem", setnull=sentinel)
        except Exception as exc:
            gs.message(f"warning: r.null setnull={sentinel} failed: {exc}")
    print("DEM_SENTINEL_MASK=65535,-9999", flush=True)

    create_args = [
        "demmap=dem",
        "slumap=slu_raw",
        f"thresh={args.thresh}",
        f"areamin={args.areamin}",
        f"cvmin={args.cvmin}",
        f"rf={args.rf}",
        f"maxiteration={args.maxiteration}",
        f"convergence={args.convergence}",
    ]
    if args.areamax:
        create_args.append(f"areamax={args.areamax}")
    if args.sfd:
        create_args.append("-s")
    print("CREATE_START method=create", flush=True)
    run_addon(os.path.join(ADDONS, "r.slopeunits.create.py"), create_args,
              label="CREATE", heartbeat=60)

    clean_args = [
        "demmap=dem",
        "slumap=slu_raw",
        "slumapclean=slu_clean",
        f"cleansize={int(args.cleansize)}",
    ]
    if args.clean_method == "条纹清理（方法2）":
        clean_args.append("-m")
    elif args.clean_method == "详细清理（方法3）":
        clean_args.append("-n")
    print(f"CLEAN_START method={args.clean_method}", flush=True)
    if args.clean_method == "详细清理（方法3）":
        print(
            "CLEAN_WARNING=详细清理（方法3）非常慢；大范围数据建议改用快速（方法1）",
            flush=True)
    clean_started = time.time()
    try:
        run_addon(os.path.join(ADDONS, "r.slopeunits.clean.py"), clean_args,
                  label="CLEAN", heartbeat=60)
        final = "slu_clean"
        print(
            f"CLEAN_STATUS=OK elapsed={int(time.time() - clean_started)} s",
            flush=True)
    except Exception as exc:
        print("CLEAN_STATUS=FAILED: " + str(exc), flush=True)
        gs.message(f"clean failed, using raw slope units: {exc}")
        final = "slu_raw"

    final = split_large_units("dem", final, args.areamin, args.areamax)

    gs.run_command("r.to.vect", input=final, output="slu_vect", type="area", overwrite=True)
    try:
        gs.run_command("r.slope.aspect", elevation="dem", aspect="aspect", overwrite=True)
        gs.mapcalc("coseno = cos(aspect)", overwrite=True)
        gs.mapcalc("seno = sin(aspect)", overwrite=True)
        gs.run_command("r.stats.zonal", base=final, cover="coseno",
                       method="sum", output="sumcos", overwrite=True)
        gs.run_command("r.stats.zonal", base=final, cover="seno",
                       method="sum", output="sumsin", overwrite=True)
        gs.run_command("r.stats.zonal", base=final, cover=final,
                       method="count", output="su_count", overwrite=True)
        gs.mapcalc(
            "cvar_slu = 1 - sqrt(sumcos*sumcos + sumsin*sumsin) / su_count",
            overwrite=True)
        gs.run_command("v.rast.stats", map="slu_vect", raster="cvar_slu",
                       column_prefix="cvar", method="average")
        try:
            gs.run_command("v.db.renamecolumn", map="slu_vect",
                           column="cvar_average,CVAR")
        except Exception:
            pass
        print("CVAR_FIELD=OK", flush=True)
    except Exception as exc:
        print("CVAR_FIELD=FAILED: " + str(exc), flush=True)
        gs.message(f"CVAR field failed: {exc}")
    try:
        try:
            gs.run_command("v.db.addcolumn", map="slu_vect",
                           columns="AREA_M2 double precision")
        except Exception:
            pass
        gs.run_command("v.to.db", map="slu_vect", option="area",
                       columns="AREA_M2", units="meters", overwrite=True)
        print("AREA_FIELD=OK", flush=True)
    except Exception as exc:
        print("AREA_FIELD=FAILED: " + str(exc), flush=True)
        gs.message(f"area field failed: {exc}")

    out = os.path.abspath(args.out).replace("\\", "/")
    if os.path.exists(args.out):
        os.remove(args.out)
    gs.run_command(
        "v.out.ogr",
        input="slu_vect",
        output=out,
        format="GPKG",
        output_layer="slope_units",
        overwrite=True,
    )
    print(f"WROTE {args.out}", flush=True)
    gs.message(f"WROTE {args.out}")


if __name__ == "__main__":
    main()




