# 分块并行斜坡单元与重合度比较（实验）

> 状态：已集成到“生成斜坡单元”工具的可选“启用分块并行（实验性）”参数；重合度比较是独立工具栏按钮。  
> 单 DEM 的斜坡单元不是天然可分块的：`r.slopeunits.create` 依赖全局地形和坡向连续性。分块后必须在重叠区处理接缝，并用单进程结果做重合度评估。

## 1. 现有进程能力

- 单 DEM 工具：CPU 线程数 + 可选分块并行（实验）；GRASS 模块大多不是多线程。
- 批量/参数扫描工具：已有 `parallel_workers`，多个独立 DEM/组合可并行。
- 单 DEM 分块并行：在“生成斜坡单元”中勾选“启用分块并行（实验性）”，或使用脚本 `scripts/tiled_parallel_slope_units.py`。

## 2. 分块并行

### ArcGIS Pro 界面

打开：

```text
Geoprocessing → Toolboxes → BasinSlopeTools → 生成斜坡单元
```

在参数底部勾选：

```text
启用分块并行（实验性，选中时警告）
```

勾选后，下面三个参数才启用：

```text
分块并行进程数 processes（1–16，建议 2–4）
分块大小 tile_size（建议 2048）
overlap（建议 256）
```

运行时会输出警告，并继续生成质量报告、GDB、导出和地图图层。

比较功能是独立工具栏按钮：

```text
比较单元
```

也可从 Toolboxes 打开：

```text
比较斜坡单元（重合度）
```

用单进程结果作为 reference，分块结果为 candidate。

### 命令行

```powershell
D:\ArcGISPro\bin\Python\envs\arcgispro-py3\python.exe `
  D:\BasinSlopeCoupling\pro_addin\scripts\tiled_parallel_slope_units.py `
  --dem D:\BasinSlopeCoupling\output\03_中间数据\working\dem_clean.tif `
  --out D:\BasinSlopeCoupling\ArcGis工程\MyProject\MiYi_Slope_tiled.gpkg `
  --processes 4 `
  --tile-size 2048 `
  --overlap 256 `
  --clean-method "快速（方法1）"
```

说明：

- `--processes`：1–16 个独立 GRASS 进程；
- `--tile-size`：分块大小（像元）；
- `--overlap`：处理缓冲区，最终裁剪回核心块；
- 输出为 `slope_units` 图层，并生成 `*_tiled_manifest.json`；
- 接缝处的单元可能被切开，必须与单进程结果比较后再决定是否使用。

## 3. 传统单进程参考

先用 ArcGIS Pro 的正常“生成斜坡单元”工具跑一遍，得到单进程参考：

```text
MiYi_Slope_reference.gpkg
```

建议使用：

```text
clean_method = 快速（方法1）
```

## 4. 重合度比较

```powershell
D:\ArcGISPro\bin\Python\envs\arcgispro-py3\python.exe `
  D:\BasinSlopeCoupling\pro_addin\scripts\compare_slope_units.py `
  --reference D:\...\MiYi_Slope_reference.gpkg `
  --candidate D:\...\MiYi_Slope_tiled.gpkg `
  --out-dir D:\...\compare_tiled `
  --cell-size 10 `
  --tolerances 1 2 5
```

输出：

```text
compare_metrics.json
compare_report.md
per_reference_matches.csv
```

指标：

- 单元数量、面积分布；
- 参考面积覆盖率；
- 候选面积纯度；
- best-match IoU 0.1–0.9 的对象 precision / recall / F1；
- 边界 F1（1/2/5 像元容差）。

## 5. 小范围验证结果（2000×2000 米易子区）

参考：单进程 4,818 个单元。  
候选：4 块、2 进程、`overlap=128`、4,876 个单元。

```text
参考面积覆盖率: 0.9833
候选面积纯度:   0.9996
IoU≥0.5 对象 F1: 0.9922
边界 F1 @1 像元: 0.9921
```

这说明该子区上分块结果与单进程结果大部分重合；但仍需跑完整米易范围，重点看接缝和大地形单元。

## 6. 结论

- 分块并行可以提速，但会改变接缝附近的单元；
- 不要把分块结果直接当作单进程结果；
- 先用本脚本做全量重合度比较，再决定是否把 `processes` 接入 Pro 工具；
- 若重合度不足，优先用批量工具并行处理多个独立 DEM，而不是切分单个 DEM。





