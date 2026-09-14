# Pipeline templates

Skeletons for a new AO real-time-control pipeline project. They follow the same
layout as rama, redwoods, daoPapyrus and daoMiniMatto and are wired end-to-end
from **generic daoTools binaries only** (`daoClock`, `daoRandImageU16Write`,
`daoCalIntensityNorm` / `daoComputeCentroids.py`, `daoMvM`, `daoLeakyIntegrator`),
so a freshly generated project builds, installs and runs immediately — with
zero-filled I2M/M2A matrices to replace as the instrument firms up.

| Template | Purpose | WFS signal extraction |
|---|---|---|
| `pyramid/` | pyramid-WFS pipeline | `daoCalIntensityNorm` |
| `shack_hartmann/` | Shack-Hartmann-WFS pipeline | `daoComputeCentroids.py` |
| `twin/` | OOPAO numerical twin (bench simulator) for either pipeline | — |

## Generating a project

```
daoNewPipeline.py --example pyramid > myWfs.yaml       # or --example shack_hartmann
daoNewPipeline.py myWfs.yaml                            # -> ./myWfs/
daoNewPipeline.py myWfs.yaml -o path --twin             # -> ./path/ and ./pathTwin/
daoNewPipeline.py myWfs.yaml --twin --git-init          # also 'git init' + first commit
```

The generator copies the matching template directory, substitutes `__NAME__`
(and `__NAME_TITLE__`) with `project.name` in every path and file, and writes
the resolved config to `config/<name>.yaml`. With `--twin` it also stamps the
`twin/` template into `<output>Twin/`, sharing the same `wfs` / `dm` parameters.

## Pipeline start-script options

`<name>Start` chooses where the WFS image comes from:

| Option | WFS source |
|---|---|
| *(default)* | the OOPAO twin — runs `<name>Twin.py` in a tmux session |
| `-random` | `daoRandImageU16Write` (random noise — pure pipeline benchmark) |
| `-sim` | nothing; you feed `<name>WfsRaw` yourself (e.g. `<name>TwinStart`, possibly on another host) |

`-g` additionally routes the big S2M/I2M matrix-vector multiply through
`daoMvMGPU` when daoTools was built with CUDA, and warns + falls back to
`daoMvM` when it was not.

The final `daoMvM` (M2A) writes to `<name>DmCmd00`; a `daoShmCombiner` stage
sums 4 DM channels — `00` loop, `01` GUI pokes (`<name>DmCtrl.py`), `02` flat,
`03` disturbance — into `<name>DmCmd`, which the twin / a real DM reads, so the
closed loop and the twin run together.

## Reconstruction & calibration

- `dm.map` (config) — 2-D actuator layout, default ALPAO DM97-15; published as
  `<name>DmMap`.
- `<name>M2A` (modes→actuators) — filled with a default KL basis by the twin
  (`<name>TwinLoadM2A.py` / auto on `<name>TwinStart`).
- `<name>I2M` — measured by `<name>Calibrate.py` (pokes the M2A modes, records
  `<name>WfsSignal`, writes `pinv`). Uses `daoToolsLib` (in daoTools; generic
  frame-grab / calibration / pupil / slaving helpers).
- The loop starts **open**; close it from `<name>Ctrl.py`.

## The twin

`twin/` is a self-contained OOPAO model (no bench data files) that reads the
combined DM command and writes both the WFS image (`<name>WfsRaw`) and a science
PSF (`<name>SciImg`) over DAO shared memory — see `twin/README.md`. It includes a
turbulence emulator, **off by default**, toggled at runtime with
`<name>TwinSetAtm.py`.

## GUIs

- `<name>Ctrl.py` — **port of `rama/gui/ramaCtrl.py`** minus the 2nd DM and the
  NN reconstructor. The reusable pieces are in daoTools, not the template:
  `daoAoWidgets` (`PgImageWidget` with pupil/illum contours, ROI 2×2 packing,
  colormaps, crosshair, scale modes; `PgModesWidget`; `SubprocessWorker`) and
  the fixed-geometry layout `daoAoCtrl.ui`. The template file only wires those
  widgets to the `<name>*` SHM and to the generic `<name>*` apps. DAO logo
  centred/enlarged, other sponsor logos gone.
- `<name>CalibrateCtrl.py` — port of `ramaCalibrateCtrl.py`; **runs the
  calibration in-process** (worker thread, progress bar) instead of shelling out
  to a terminal. Also Compute CM and DM modulation.
- `<name>DmCtrl.py` — mode-slider DM poke panel (→ `<name>DmCmd01`).

## Generic helper apps

`<name>Ctrl.py` / `<name>CalibrateCtrl.py` drive these (each just wires the
`<name>` SHM — the reusable math is in `daoToolsLib`):

`<name>CloseLoop.py` `<name>OpenLoop.py` `<name>SetLoopGain.py`
`<name>SetLoopLeak.py` `<name>Flat.py {save|load|reset}` `<name>Ref.py
{set|reset|save|load}` `<name>TakeBg.py {wfs|sci} N` `<name>SetCam.py`
`<name>Calibrate.py` `<name>ComputeCM.py` `<name>ModulateDM.py`

## Editing the templates

The files here use the literal tokens `__NAME__` and `__NAME_TITLE__`. Keep
them runnable-by-substitution: don't hard-code a project name, and if you add a
WFS-specific parameter, read it from the YAML config at runtime (see how
`shack_hartmann/scripts/__NAME__Start` pulls `subaSize` / `nbSuba`) rather than
introducing a new generation-time token.
