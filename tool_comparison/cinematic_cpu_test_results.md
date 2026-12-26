# Cinematic Look CPU Test Results (PR #77 / `main` @ `5ce360b`)

**Date:** Dec 25, 2026  
**Environment:** Ubuntu 26.04.1 LTS (WSL2), CPU `Intel(R) Core(TM) Ultra 5 226V`, **no GPU exposed to WSL Linux**, Blender 4.2.0 (Cycles CPU, 64 samples).

## Test Render Summary (1 + 3 + 3 Frames)

| Example | Frames Tested | Total Wall Time | Time / Frame | Peak RSS | Full-Series CPU Estimate | Sample Image |
| --- | --- | --- | --- | --- | --- | --- |
| **Strömgren** | `0:0` (1 frame) | 30m 25.8s | 30m 26s | 3.81 GB | 30m (1 frame) | `cinematic_cpu_tests/stromgren_0000.png` |
| **Star Formation** | `69:71` (3 frames) | 28m 22.9s | ~9m 28s | 2.61 GB | ~22.2 hours (141 frames) | `cinematic_cpu_tests/star_formation_0071.png` |
| **Planet Impact** | `150:152` (3 frames, `Output_cine_test`) | 20m 15.7s | ~6m 45s | 1.20 GB | ~112.6 hours / 4.7 days (1,001 frames) | `cinematic_cpu_tests/planet_impact_0152.png` |

## Pipeline Reruns
- **Strömgren (`astrocanvas run pipeline.json`):** 4m 59.2s, 5.44 GB peak RSS (1 frame).
- **Planet Impact (`150:152`, `export.viewer.enabled=false`):** 5m 14.8s (~1m 45s/frame), 3.79 GB peak RSS.

## Next Step
Full-series cinematic renders + flicker checks are being moved to the CUHK Slurm GPU cluster (`gpus.phy.cuhk.edu.hk`); test inputs are already synced to `~/astrocanvas_gpu/inputs/`.
