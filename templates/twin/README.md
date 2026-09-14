# __NAME__Twin

OOPAO **numerical twin** for the `__NAME__` pipeline — inspired by `rama/twin`.

It plays the optical bench only: it waits for DM commands on DAO shared memory,
propagates turbulence + DM through an OOPAO model of the WFS, and writes the
resulting detector frame back to DAO shared memory. The AO reconstruction and
control loop stay in the `__NAME__` pipeline.

```
   /tmp/__NAME__DmCmd.im.shm  ─►  dm.coefs      (combined: loop + GUI + flat,
                                    │            summed by daoShmCombiner)
             ngs ** [atm] * tel * dm * wfs   +   src ** [atm] * tel * dm * sci_cam
                                    │                          │
   wfs.cam.frame ─► __NAME__WfsRaw.im.shm     sci_cam.frame ─► __NAME__SciImg.im.shm
                    (uint16)                                   (float32 PSF)
```

Turbulence starts **off** (`atm.enable: false` in the config).

The twin reads the *combined* `__NAME__DmCmd`, so it follows the closed loop and
manual DM pokes together — the loop and the twin run at the same time.

Only the core `OOPAO` package is required (no bench data files) — the whole
model is built from `config/__NAME__Twin.yaml`.

## Files

| Path | Role | rama/twin equivalent |
|---|---|---|
| `apps/__NAME__TwinModel.py` | build tel / ngs / src / dm / wfs / atm / sci_cam from YAML | `Rama.py` |
| `apps/__NAME__TwinItf.py` | DAO SHM bridge (read DmCmd, write WfsRaw + SciImg) | `rama_dao_itf.py` |
| `apps/__NAME__Twin.py` | bench-simulator realtime loop | `ramatwin_dao.py` |
| `apps/__NAME__TwinSetAtm.py` | turbulence on/off, set r0 at runtime | `ramatwin_set_atm_*` |
| `apps/__NAME__TwinLoadM2A.py` | write a default KL/Zernike M2A into the pipeline | `ramaComputeCM.py` |
| `config/__NAME__Twin.yaml` | telescope / source / DM / WFS / atmosphere params | `parameter_files/` |

## Default M2A

The pipeline ships `__NAME__M2A` zero-filled. `__NAME__Twin.py` computes a KL
modal basis from this model and writes it into `/tmp/__NAME__M2A.im.shm` on
startup (disable with `--no-m2a`); `__NAME__TwinLoadM2A.py` does the same as a
one-shot (`--zernike` for a Zernike basis instead). This is a real modes→
actuator matrix — only `__NAME__I2M` still needs an interaction matrix before
the loop closes.

## Build

```
waf configure --prefix=$DAOROOT && waf && waf install
```

## Run

```
# 1. start the pipeline without its own image source
__NAME__Start -sim

# 2. start the twin (it now feeds __NAME__WfsRaw and __NAME__SciImg)
__NAME__TwinStart              # turbulence off; add --atm to start it on
```

Runtime turbulence control:

```
__NAME__TwinSetAtm.py off
__NAME__TwinSetAtm.py on
__NAME__TwinSetAtm.py --r0 0.10
```

## Closing the loop against the twin

`__NAME__TwinLoadM2A.py` (auto on twin start) writes a real modal M2A. The
interaction matrix is then measured from the pipeline side with
`__NAME__Calibrate.py`, which pokes those modes and writes `__NAME__I2M`. After
that, close the loop from `__NAME__Ctrl.py`.

Note: the twin's DM actuator count and WFS signal size are whatever the OOPAO
model produces; `__NAME__TwinItf` resizes DM commands and centre-fits the WFS /
PSF frames so the wiring always runs, and `__NAME__Calibrate.py` fits its I2M to
the pipeline SHM shape. For the pyramid you still want to derive a real
`__NAME__WfsValidPix` / `IllumPix` from the twin reference frame as the geometry
firms up.
