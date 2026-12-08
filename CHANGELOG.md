# Changelog

[English](CHANGELOG.md) | [简体中文](CHANGELOG.zh-CN.md)

All notable changes to this project are documented here. The application version follows `VERSION`; the Tools cache revision follows `TOOLS_REVISION`.

## 0.8.6 — 2026-12-08

### Fixed

- Fixed tiled/parallel and comparison subprocesses launching `ArcGISPro.exe` instead of Python when run inside an ArcGIS Pro Python Toolbox. A new `_python_executable()` resolver selects the ArcGIS Pro Python environment.
- This also fixes the same latent issue in batch parallel workers and the hidden tiled tool.
- Tiled run no longer appears to hang after "converting to temporary GeoTIFF"; `[tiled]` progress now follows.

### Changed

- Version 0.8.6; Tools revision `2026-12-08.1`.
- No UI behavior change; tiled mode remains experimental.

## 0.8.5 — 2026-12-07

### Added

- **Compare slope units** is now a dedicated ribbon button on the `R.slopeunits` tab; it opens the overlap comparison tool directly.
- The single-DEM **Generate slope units** tool now has optional tiled/parallel parameters: `Enable tiled parallel mode`, `processes`, `tile_size` and `overlap`.

### Changed

- Tiled mode is integrated into the main Generate tool instead of being a separate toolbox tool.
- The extra tiled parameters are disabled until tiled mode is enabled.
- Selecting tiled mode shows a parameter warning and an execution warning; use the comparison tool before operational use.
- Removed the separate **Tiled parallel slope units (experimental)** entry from the toolbox list.

### Fixed

- Tiled merge now applies a 0.01 m coordinate precision pass, eliminating ArcGIS Shape integrity errors at tile seams.
- Tiled output no longer triggers the GeoPandas empty-geometry warning.

### Notes

- Version 0.8.5; Tools revision `2026-12-07.1`.
- Tiled mode remains **experimental**: slope units are not strictly tile-independent at seams.

## 0.8.4 — 2026-12-06

### Added

- New Python Toolbox tool **Tiled parallel slope units (experimental)**:
  split one DEM into overlapping tiles, run independent GRASS processes,
  clip to core tiles and merge. Parameters include `processes` (1–16),
  `tile_size` and `overlap`.
- New Python Toolbox tool **Compare slope units (overlap)**:
  compares a single-process reference with a tiled/parallel candidate and
  reports area coverage/purity, object precision/recall/F1 and boundary F1
  at 1/2/5 cell tolerances.
- Real-time `CREATE`/`CLEAN` logs, a 60 s heartbeat and an explicit warning
  when the slow detailed clean method 3 is selected.

### Fixed

- `r.slopeunits.clean` method 3 now parses GRASS region resolution as numbers.
- `AREA_M2` no longer fails when the clean output already contains the column.
- Tile-mode auto-split remains after clean; test candidate outputs against a
  single-process reference before using them operationally.

### Changed

- Version 0.8.4; Tools revision `2026-12-06.2`.
- Tiled mode is intentionally **experimental** because slope units are not
  strictly tile-independent at seams.

## 0.8.3 — 2026-12-03

### Fixed

- `r.slopeunits.clean.py` method 3 crashed with `TypeError: 'builtin_function_or_method' object is not iterable` because `lista2.splitlines` was not called. Clean now completes.
- Fallback `cat=1` / oversized units are now split with `r.watershed` after clean; the split categories are merged back without changing normal slope units.
- `AREA_M2` calculation no longer fails when the clean output already has that column.
- Added `SPLIT_LARGE` status to the GRASS log and quality report run manifest.

### Changed

- Version 0.8.3; Tools revision `2026-12-03.1`.
- Large-unit split threshold defaults to `max(areamin × 50, 1% of DEM area)` when `areamax` is empty; explicit `areamax` is honored.

## 0.8.2 — 2026-11-18

### Added

- Single DEM **CPU threads** parameter (0=auto, 1–64), passed to GRASS/OpenMP thread environment variables.
- Explicit mode banner reports the CPU thread setting.

### Changed

- Choice 1 now accepts GeoTIFF/IMG/ASC only; `hdr.adf` must use Choice 2 (ESRI Grid folder).
- Version 0.8.2; Tools revision `2026-11-18.3`.

## 0.8.1 — 2026-11-18

### Fixed

- About window now shows the build version dynamically instead of the old hard-coded 0.7.
- ESRI Grid folder selector is now the second parameter, directly below the DEM file input.
- Grid normalization also finds the grid in an arbitrary immediate subfolder.

### Changed

- Version 0.8.1; Tools revision `2026-11-18.2`.

## 0.8.0 — 2026-11-18

### Added

- ESRI Grid folder input: select the folder containing `hdr.adf` when the file dialog does not expose the file directly.
- Installer language persistence: the selected English/Chinese language is written to `%LOCALAPPDATA%\BasinSlopeTools\install_language.txt`.
- Plugin language follows the installer selection for Python Toolbox labels/messages, ribbon captions, quality-report window and update window.
- Tool metadata with parameter descriptions for the three geoprocessing tools.
- Explicit parallel-mode banner and worker count at run start.

### Changed

- Version 0.8.0; Tools revision `2026-11-18.1`.
- `parallel_workers` label clarified as `1=serial, 2–4 recommended`.
- Batch/sweep progress labels now include the parallel state.
- Installation and troubleshooting docs updated for the ESRI Grid folder and language setting.

## 0.7.0 — 2026-11-15

### Added

- Process-based parallel batch and parameter-sweep execution.
- `parallel_workers` parameter (default 2; 1 = serial, 2–4 recommended, maximum 8).
- Each worker owns a separate ArcGIS Pro Python/GRASS process and temporary GRASS project.
- Parallel run summaries, resume state and failure reporting remain compatible with the serial path.

### Changed

- Version 0.7.0; Tools revision `2026-11-15.1`.
- Batch/sweep documentation now describes parallel child processes.

## 0.6.0 — 2026-11-14

### Added

- In-add-in update center: GitHub Release check, bilingual release notes, asset download, SHA256 verification and deferred installer.
- `检查更新` button and automatic background check on first plugin tool use.
- One-click ZIP bundle containing GPKG/GDB, quality reports, preview, manifest and optional exports.
- Optional Shapefile, GeoJSON and CSV attribute exports.
- Geometry validity (`CheckGeometry`) and overlap-ratio checks in the quality report.
- Cross-process lock for quality history and batch/sweep state files.
- Explicit overwrite switch for existing outputs.
- Uninstall/install guard for running GRASS/Python analysis processes.

### Changed

- Version 0.6.0; Tools revision `2026-11-14.1`.
- Installer asset names updated to 0.6.

## 0.5.0 — 2026-11-11

### Added

- Shape compactness (Polsby-Popper `4πA/P²`) and sliver-rate metrics in the quality report.
- Quality score now combines CVAR (45%), area (25%), shape (20%) and clean status (10%).
- Automatic quality-report preview PNG embedded in the HTML report.
- Quality score/grade columns in batch and sweep summaries.
- Task-level progressor messages for batch and parameter-sweep runs.
- Environment record (GRASS version, ArcGIS Pro version, Python, tool version, Tools revision) in the quality report and `run_manifest.json`.
- Quality-report window refresh now reloads the history index instead of only re-navigating the current HTML.
- Unit tests for shape/sliver scoring; release workflow remains documented in `docs/BUILDING.md`.
- Simplified bilingual installer: language selection first, then bilingual licence, percentage progress and localized detailed events; smaller 640×520 window without decorative images.

### Changed

- Version bumped to 0.5.0; Tools revision `2026-11-11.1`.
- Installer/asset names updated to 0.5.

### Known limitations

- Full 7,895 × 7,895 DEM benchmark is not included.
- Batch/sweep are sequential; no queue cancellation.
- Symbolisation and add-to-map are not CI-tested.
- Pro 3.0–3.6 are target-compatible but not all tested.
- Installer is unsigned.
- The quality score is a relative heuristic, not absolute accuracy.

## 0.4.0 — 2026-11-11

First public GitHub release.

### Added

- ArcGIS Pro add-in with five commands: single DEM, batch, parameter sweep, quality report and about/licences.
- Python Toolbox backed by GRASS GIS 8.5 `r.slopeunits.create` / `r.slopeunits.clean`.
- Portable installer with licence acceptance, three-step wizard, progress bar and detailed event log.
- ESRI Grid / `.adf` DEM support: select `hdr.adf`; the parent grid directory is resolved automatically.
- Non-ASCII and Chinese path support through an ASCII temporary link/copy before GRASS starts.
- `65535` / `-9999` DEM value masking before GRASS processing.
- Quality report history, previous-report comparison, and a 0–100 generation quality score.
- Batch/sweep resumable state and per-task `batch_summary.csv` / `sweep_summary.csv`.

### Fixed

- Installer Pro version check now targets ArcGIS Pro 3.0–3.7 explicitly.
- Installer finish-page button overlap and close-during-install guard.
- Empty backup directory left after successful installation.
- Quality report opened the oldest rather than newest history entry.
- Quality report feature count when `AREA_M2` is missing.
- Log filename collisions within the same second.
- Unbounded growth of quality-report history files.
- GDB output documentation now uses `<output>.gdb`.

### Known limitations

- Full 7,895 × 7,895 DEM benchmark is not included.
- Batch/sweep are sequential and do not expose cancellation.
- Symbolisation and add-to-map are not CI-tested.
- Installer is unsigned.
- 3.0–3.6 target compatibility is not verified on every Pro release.
- The quality score is a relative heuristic, not an absolute accuracy metric.


