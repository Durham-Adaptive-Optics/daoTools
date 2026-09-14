# __NAME__

Baseline AO real-time-control pipeline — **pyramid WFS**.

Scaffolded from `daoTools/templates/pyramid`. Every processing stage is wired
from the generic daoTools binaries (no project-specific C code), the WFS image
is fed by a random-noise placeholder source instead of a real camera, and the
I2M/M2A reconstruction matrices are zero-filled. It builds, installs and runs
end-to-end out of the box so you can verify the SHM wiring, then you replace
the source stage and the matrices with real ones as the project matures — see
rama, redwoods or daoPapyrus for what that looks like once it grows up.

## Pipeline

```
[Clock] -> [Random source] -> __NAME__WfsRaw
              |
        daoCalIntensityNorm
              |
        __NAME__WfsSignal
              |
         daoMvM (I2M)
              |
         __NAME__Modes
              |
       daoLeakyIntegrator
              |
        __NAME__LoopCmd
              |
         daoMvM (M2A)
              |
       __NAME__DmCmd00 ──┐
       __NAME__DmCmd01 ──┤  daoShmCombiner
       __NAME__DmCmd02 ──┤        |
       __NAME__DmCmd03 ──┘        |
                          __NAME__DmCmd  ──►  twin / real DM
```

## Build

```
waf configure --prefix=$DAOROOT
waf
waf install
```

## Run

```
__NAME__Start           # WFS image from the OOPAO twin (__NAME__Twin.py)
__NAME__Start -random    # WFS image from daoRandImageU16Write (pipeline benchmark)
__NAME__Start -sim       # no image source — feed __NAME__WfsRaw yourself
__NAME__Start -g         # route the big I2M MVM through daoMvMGPU if CUDA is available
__NAME__Stop
```

The loop starts **open** (`__NAME__LoopEnable = 0`); close it from the GUI once
`__NAME__I2M` is calibrated.

Control a running pipeline from the GUI (port of `rama/gui/ramaCtrl.py`, minus
the 2nd DM):

```
__NAME__Ctrl.py         # WFS + PSF + DM + modes views, loop close/open, gain/leak,
                        # background, flat, reference, calibrate, camera panel
__NAME__CalibrateCtrl.py  # calibration panel (Run Calibration / Compute CM / Modulate)
__NAME__DmCtrl.py       # mode-slider DM poke panel
```

The `__NAME__Ctrl.py` buttons call the generic `apps/__NAME__*` above; the
reusable widgets (`PgImageWidget`, `PgModesWidget`, …) and the window layout
(`daoAoCtrl.ui`) live in daoTools, not here.

## Calibration

`__NAME__I2M` ships zero-filled. With the pipeline running (twin feeding the
WFS), open `__NAME__CalibrateCtrl.py` and hit **Run Calibration** (it pokes the
`__NAME__M2A` modes, records `__NAME__WfsSignal`, writes `I2M = pinv(IM)` and
saves the raw IM) — or run `__NAME__Calibrate.py` from a shell. Then close the
loop from `__NAME__Ctrl.py`. `__NAME__M2A` itself is filled with a default KL
basis by the twin. The calibration math is `daoToolsLib` (part of daoTools).

## Layout

| Path | Contents |
|---|---|
| `config/__NAME__.yaml` | WFS / DM (incl. `dm.map`) / sci / loop parameters |
| `apps/__NAME__CreateShm.py` | Creates every SHM segment for the pipeline |
| `apps/__NAME__Calibrate.py` | Measures the interaction matrix → `__NAME__I2M` |
| `apps/__NAME__ComputeCM.py` | Re-invert the saved IM (retune SVD / mode count) |
| `apps/__NAME__{Close,Open}Loop.py` `__NAME__SetLoop{Gain,Leak}.py` | Loop control |
| `apps/__NAME__Flat.py` / `__NAME__Ref.py` | `{save,load,reset}` flat / `{set,reset,save,load}` reference |
| `apps/__NAME__TakeBg.py` | Average N frames → `__NAME__{Wfs,Sci}Bg` |
| `apps/__NAME__SetCam.py` | Write the camera-control SHM interface (real hw reads it) |
| `apps/__NAME__ModulateDM.py` | Sinusoidal modal disturbance on `__NAME__DmCmd03` |
| `scripts/__NAME__Start` / `__NAME__Stop` | Launch / stop the pipeline |
| `gui/__NAME__Ctrl.py` | Main control panel — ramaCtrl layout (no 2nd DM); widgets + `.ui` come from daoTools |
| `gui/__NAME__CalibrateCtrl.py` | Calibration panel (ramaCalibrateCtrl port); runs in-process, no terminal |
| `gui/__NAME__DmCtrl.py` | Mode sliders → `M2A @ modes` → `__NAME__DmCmd01` |

## DM command channels

`__NAME___6_DMCOMB` runs `daoShmCombiner`, summing four DM channels into the
final `__NAME__DmCmd` (read by the twin or a real DM controller):

| Channel | Written by |
|---|---|
| `__NAME__DmCmd00` | closed loop (the `daoMvM` M2A stage) |
| `__NAME__DmCmd01` | manual pokes (`__NAME__DmCtrl.py`) |
| `__NAME__DmCmd02` | static flat / NCPA offset (zero by default) |
| `__NAME__DmCmd03` | disturbance / turbulence injection (open-loop test signal) |

So the closed loop and the twin/GUI drive the DM at the same time.

`__NAME__M2A` starts zero-filled but the twin populates it with a default KL
modal basis (`__NAME__TwinLoadM2A.py`, or automatically on `__NAME__TwinStart`),
so `__NAME__DmCtrl.py` and the modal loop are meaningful once a real `I2M` exists.

## Other SHM

| SHM | Contents |
|---|---|
| `__NAME__DmMap` | 2-D actuator layout from `dm.map` (default ALPAO DM97-15) |
| `__NAME__SciImg` / `__NAME__SciBg` | science-camera PSF (written by the twin) and its background |

## Next steps

- Swap the `__NAME___1_SOURCE` stage for a real camera controller.
- Replace the flattened valid-pixel mask (`__NAME__WfsValidPix`) with a real
  pupil / pyramid-quadrant mask as the project's geometry firms up.
- `dm.map` in the config is the ALPAO DM97-15 layout by default; drop in a
  DM192 / DM468 / DM820 map for a different mirror.
