# __NAME__ twin

The OOPAO numerical twin of the `__NAME__` pipeline, in the project's `twin/`
folder (daoTools' `daoNewPipeline.py`): a bench simulator. It reads the DM command the
pipeline writes and writes back the WFS frame and a science image, through the
pipeline's shared memories, so the pipeline runs and closes its loop without
hardware. It is built from `config/__NAME__Twin.yaml` alone (no bench data).

```mermaid
flowchart LR
    subgraph twin["the twin: OOPAO, tmux __NAME__Twin"]
        atm["atmosphere<br/>r0, wind, phase screen"] --> tel["telescope"] --> dm["DM<br/>dm.map actuators"]
        dm --> wfs["WFS<br/>pyramid or Shack-Hartmann"]
        dm --> sci["science camera<br/>(PSF)"]
    end
    subgraph pipe["the pipeline: __NAME__Start"]
        chain["WFS front -> I2M -> integrator<br/>-> M2A -> DM channels combiner"]
    end
    wfs -->|WfsRaw| chain
    chain -->|DmCmd| dm
    sci -->|SciImg| guis["GUIs: __NAME__Ctrl.py ..."]
    ctrl["__NAME__TwinCtrl.py<br/>__NAME__TwinSetAtm.py"] -->|"TwinAtmEnable, TwinAtmR0,<br/>TwinAtmWind, TwinAtmSeed"| atm
    twin -.->|"KL basis at start<br/>(when M2A is zero)"| m2a["M2A"]
```

One step per DM command: the twin waits for the pipeline's answer to its last frame
(`DmCmd`), advances the turbulence, propagates, and writes the next `WfsRaw` and `SciImg`:
the loop runs as fast as the pipeline and OOPAO allow, with one frame of delay, as a bench.

Inside the model:

```mermaid
flowchart LR
    dmcmd["DmCmd<br/>(the pipeline's DM command)"] --> dm["OOPAO DM<br/>dm.map actuators"]
    atm["atmosphere<br/>(on / off, r0)"] --> tel["telescope"]
    tel --> dm
    dm --> wfs["OOPAO WFS<br/>pyramid or Shack-Hartmann"]
    dm --> sci["science camera<br/>(PSF)"]
    wfs -->|WfsRaw| pipe["the pipeline"]
    sci -->|SciImg| gui["GUIs"]
```

Each step: wait for a new DM command, advance the turbulence (when on), propagate
the guide star to the WFS and the science source to the camera, write both
frames. The pipeline's answer to a frame is the next command, so the twin runs
as fast as the loop and OOPAO allow (a few hundred Hz for the default sizes).


## Install and run

It is installed with the project: `waf configure --prefix=$DAOROOT && waf install`
at the project's top installs the pipeline and the twin (`$DAOROOT/bin`, its
configuration in `$DAODATA/config`). Then:

```bash
__NAME__Start              # the pipeline, which starts the twin (its default source)
__NAME__Start --atm        # the same, turbulence on
```

or the twin by hand, with the pipeline started without a source (or the twin on
another host sharing the SHMs):

```bash
__NAME__Start --sim
__NAME__TwinStart [--atm]
```

It needs [OOPAO](https://github.com/cheritier/OOPAO), installed apart in the
`python3` the twin runs with (`daoNewPipeline.py` offers to; `waf configure` warns
when it is missing; `__NAME__TwinStart --check` exits 0 when the twin can run):

```bash
python3 -m pip install oopao                                        # the PyPI release
python3 -m pip install git+https://github.com/cheritier/OOPAO.git   # or the latest code
```


## Scripts

| Script | |
|---|---|
| `__NAME__TwinStart [options]` | start `__NAME__Twin.py` in the tmux session `__NAME__Twin` (off the pipeline's real-time CPUs); the options go to `__NAME__Twin.py` |
| `__NAME__TwinStop` | stop it, remove its control shared memories |
| `__NAME__Twin.py [--atm] [--no-m2a] [-n N] [--print-every K]` | the simulator: `--atm` turbulence on at start; `--no-m2a` never write the KL basis into `__NAME__M2A` (by default: only when it is zero); `-n` stop after N steps (default: never); `--print-every` status line period |
| `__NAME__TwinCtrl.py` | the twin's control panel: start, restart, stop; turbulence on / off, r0 (and the seeing), wind speed, a new phase screen, live; turbulence at start |
| `__NAME__TwinSetAtm.py on\|off` / `--r0 R` / `--wind V` / `--new-screen` | the same from the command line, while it runs |
| `__NAME__TwinLoadM2A.py [--zernike]` | replace `__NAME__M2A` with a modal basis computed from the model: KL (default) or Zernike; calibrate again after |
| `__NAME__TwinModel.py` | build the model and print its geometry (a check of the configuration) |

```bash
__NAME__TwinSetAtm.py on          # turbulence
__NAME__TwinSetAtm.py --r0 0.10   # stronger
__NAME__TwinSetAtm.py off
```


## Model

`__NAME__TwinModel.py` builds the OOPAO objects; `__NAME__TwinItf.py` is the only
part touching DAO. The configuration holds the optics (`sim`, `atm`) and the WFS
type; the geometry comes from the pipeline's shared memories (`__NAME__DmMap`,
`__NAME__WfsRaw`, `__NAME__WfsSubaMask`, `__NAME__SciImg`, `__NAME__M2A`), so it
always matches the pipeline, which must be started first:

| `config/__NAME__Twin.yaml` | |
|---|---|
| `sim.telescopeDiameter`, `centralObstruction`, `samplingTime` | telescope [m], fraction, step [s] |
| `sim.sourceBand`, `sourceMagnitude`, `sciBand` | guide star and science bands |
| `sim.mechCoupling` | DM influence functions |
| `sim.dmCommandUnit` | meters of OPD per DM command unit: `4e-6`, commands normalised, ±1 = ±4 µm (room for r0 = 8 cm on 8 m with the 97-actuator DM; calibrate again after changing it) |
| `sim.dmClip` | commands clipped to ±`dmClip` (default 1), as a real DM saturates; the status line counts the saturated actuators; `null`: never |
| `sim.lightRatio` | WFS valid sub-aperture threshold |
| `sim.psfSampling` | science PSF sampling [pixels per lambda/D] |
| `sim.modulation`, `pyrPupilResElements`, `pyrPixSeparation` | pyramid: modulation [lambda/D], pupil sampling, pupil separation [pixels] |
| `atm.enable`, `r0`, `L0`, `windSpeed`, ... | turbulence (off by default), layers |

The geometry follows the pipeline:

- **DM**: the actuators of `__NAME__DmMap` (`dm.map` of the pipeline), in the order of the DM command (row by row,
  as the GUIs draw the map), on a pitch of D / (map size - 1).
- **Shack-Hartmann**: the sub-apertures of `__NAME__WfsSubaMask`, the frame of
  the pipeline; OOPAO's valid sub-apertures are close to the pipeline's circular
  pupil (measure the pipeline's with `__NAME__ValidPix.py`).
- **Pyramid**: OOPAO's frame, centre-cropped or padded to the pipeline's frame;
  its pupil images match the pipeline's default Pup (`wfs.pupilDiameter` 32,
  `pupilSeparation` 34, from `pyrPupilResElements` and `pyrPixSeparation`);
  measure the illuminated pixels on it with `__NAME__ValidPix.py`.

At start-up the twin writes a KL basis (as many modes as the pipeline has, at
most what the DM allows) into `__NAME__M2A`, when M2A is still zero; the
pipeline's `__NAME__Calibrate.py` then measures the interaction matrix on those
modes and saves the basis with it. A KL basis computed again can differ (signs,
rotations within degenerate modes), so the twin never replaces a basis the
pipeline has loaded; `__NAME__TwinLoadM2A.py` does, and the interaction matrix
must then be measured again.
