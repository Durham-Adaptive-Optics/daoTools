# Pipeline templates

`daoNewPipeline.py` turns a short YAML description of a wavefront sensor and a
deformable mirror into a complete AO real-time pipeline project, built only from
generic daoTools programs. A generated project builds, installs and runs at once,
in simulation with the OOPAO twin or with random frames, and then on the bench
once a camera and a DM driver write and read its shared memories.

| Template | What it makes |
|---|---|
| `common/` | the pipeline, whatever the WFS: start / stop, shared memories, the real-time chain, calibration, loop, GUIs and a launchpad |
| `pyramid/` | over `common/`: what is pyramid (`__NAME__Wfs.py`: its shared memories and the front of the chain; reference, valid pixels, README) |
| `shack_hartmann/` | over `common/`: what is Shack-Hartmann (the same files) |
| `twin/` | the OOPAO numerical twin of either one, in the project's `twin/`: a bench simulator, with turbulence |

Each generated project has its own README with every script and its options;
the template READMEs are those files before the name substitution:
[pyramid](pyramid/README.md), [Shack-Hartmann](shack_hartmann/README.md),
[twin](twin/README.md).


## Quick start

1. **Describe the system** (start from an example, then edit it):

   ```bash
   daoNewPipeline.py --example shack_hartmann > myAos.yaml     # or --example pyramid
   ```

2. **Generate the project**, the pipeline and its OOPAO twin in one folder:

   ```bash
   daoNewPipeline.py myAos.yaml -o ~/dev/myAos
   ```

3. **Install it** (scripts in `$DAOROOT/bin`, configuration in `$DAODATA/config`):

   ```bash
   cd ~/dev/myAos
   waf configure --prefix=$DAOROOT && waf install
   ```

4. **Run it**: open the launchpad (everything from buttons: pipeline, twin, GUIs, tools)

   ```bash
   myAos
   ```

   or control it by command line, with one of three sources:

   ```bash
   myAosStart                 # the pipeline, fed by the twin (simulated bench, needs OOPAO)
   myAosStart --random        # the pipeline on random frames: no optics, a benchmark
   myAosStart --sim           # the pipeline alone: a camera (or a twin elsewhere) writes myAosWfsRaw
   myAosCtrl.py               # the control GUI
   myAosStop                  # stop everything
   ```

5. **Close the loop** (with the twin):

   ```bash
   myAosRef.py set            # reference, flat wavefront
   myAosCalibrate.py          # interaction matrix -> I2M (saved, reloaded by each start)
   myAosCloseLoop.py
   myAosTwinSetAtm.py on      # turbulence
   ```

The project name is the output folder's name (`myAos`, for "my AO system"): it
prefixes every script (`myAosStart`, `myAosCalibrate.py`...), shared memory
(`/tmp/myAosWfsRaw.im.shm`...) and tmux session (`myAos_PIPELINE`...).

The twin needs [OOPAO](https://github.com/cheritier/OOPAO); when it is missing,
step 2 says how to install it and offers to, and step 3 warns. The pipeline
installs and runs without it (`--random`, `--sim`).

### Or with the GUI

`daoNewPipelineGui.py` does steps 1 to 4 from one window: choose the WFS type,
the name and the folder, fill in the dimensions (the YAML on the right follows
and can also be edited by hand), then click *1. Create the project*,
*2. Build and install* (into `$DAOROOT`) and *3. Open the launchpad*. It checks
for OOPAO and can install it (`pip install oopao`).

```bash
daoNewPipelineGui.py                      # default: ~/dev/myAos
daoNewPipelineGui.py -o ~/aos --name bench
```

![daoNewPipelineGui](../docs/source/_static/daoNewPipelineGui.png)

### `daoNewPipeline.py` options

```
daoNewPipeline.py [-h] [-o OUTPUT] [--name NAME] [--no-twin]
                  [--install-oopao {github,pypi}] [--no-install]
                  [--git-init] [--example {pyramid,shack_hartmann}] [config]
```

| Option | |
|---|---|
| `config` | the YAML description (start from `--example`) |
| `-o OUTPUT` | output folder; its name is the project name (default: `project.name` of the config, in the current folder) |
| `--name NAME` | project name, if it must differ from the folder's name |
| `--no-twin` | without the OOPAO twin (by default in `OUTPUT/twin`, installed with the project) |
| `--install-oopao pypi\|github` | install OOPAO if python3 cannot import it, without asking: the PyPI release (`oopao`) or the latest code (GitHub, cheritier/OOPAO) |
| `--no-install` | never offer to install OOPAO, only say how |
| `--git-init` | `git init` the project and make a first commit |
| `--example TYPE` | print an example configuration and exit |
| `-h` | the help |

The output folder must not exist, or be empty.

**OOPAO.** The twin runs on [OOPAO](https://github.com/cheritier/OOPAO), installed
apart. `daoNewPipeline.py` checks that `python3` (the one the twin runs with) can
import it. If not, it prints the two install commands
(`python3 -m pip install oopao`, or `... git+https://github.com/cheritier/OOPAO.git`;
`--user` outside a virtualenv or conda environment) and, in a terminal, asks
whether to run one. Nothing is installed without that answer or
`--install-oopao`. The project's `waf configure` warns when OOPAO is missing,
`<name>TwinStart` refuses to start and says how to install it, and `<name>Start`
then falls back to `--random`.

### The configuration

```yaml
project:
  name: myAos         # replaced by the -o folder's name or --name
wfs:
  type: shack_hartmann
  nbSuba: 16          # sub-apertures across (the frame is nbSuba*subaSize square)
  subaSize: 8         # pixels per sub-aperture
  nModes: 80          # modes reconstructed, fewer than the actuators
  obstruction: 0.0    # central obstruction (fraction of the diameter)
  lightRatio: 0.5     # valid sub-aperture: this fraction inside the pupil
  threshold: 0.1      # centroider threshold, fraction of each spot's maximum
  minFlux: 0.0        # sub-apertures with less flux give slopes (0, 0)
dm:
  nActuators: 97
  map: [...]          # 2-D actuator layout, 1 = an actuator (default: ALPAO DM97-15)
loop:
  rateHz: 500         # frame rate of the --random source
  gain: 0.3
  leak: 0.999
```

`cameras.wfs.ctrl` and `cameras.sci.ctrl` (optional): the command of each camera's
control GUI (fps, gain...), opened by the control GUI's camera buttons; empty, the
buttons are greyed (the template drives no camera).

A pyramid gives `sizeX` and `sizeY` (the frame) instead of the sub-aperture grid;
and the 4 pupil images (`pupilDiameter`, `pupilSeparation`): the signal's pixels
(Pup) are those discs widened by `pupilMargin`; the illuminated pixels (Illum) are
measured later (`myAosValidPix.py`). `sci.pixels`
(optional) sizes the science image.


## The pipelines

Every stage is a daoTools program reading and writing shared memories; the
loop closes through a leaky integrator **on the modes**, then the M2A, and a
combiner adds the DM channels. As one process per stage (`--separate`):

**Pyramid**

```mermaid
flowchart LR
    cam["camera / twin"] -->|WfsRaw| norm["daoCalIntensityNorm<br/>bg, flat, valid pixels,<br/>minus reference"]
    norm -->|WfsSignal| i2m["daoMvM<br/>I2M"]
    i2m -->|Modes| int["daoLeakyIntegrator<br/>on the modes"]
    int -->|LoopCmd| m2a["daoMvM<br/>M2A"]
    m2a -->|DmCmd00| comb["daoShmCombiner"]
    pokes["DmCmd01 pokes<br/>DmCmd02 flat<br/>DmCmd03 disturbance"] --> comb
    comb -->|DmCmd| dm["DM / twin"]
```

**Shack-Hartmann**

```mermaid
flowchart LR
    cam["camera / twin"] -->|WfsRaw| cal["daoPixelCalibrate<br/>bg, flat"]
    cal -->|WfsImCal| cen["daoComputeCentroidRelativeRef<br/>valid sub-apertures,<br/>minus reference slopes"]
    cen -->|WfsSignal| i2m["daoMvM<br/>I2M, on the slopes"]
    i2m -->|Modes| int["daoLeakyIntegrator<br/>on the modes"]
    int -->|LoopCmd| m2a["daoMvM<br/>M2A"]
    m2a -->|DmCmd00| comb["daoShmCombiner"]
    pokes["DmCmd01 pokes<br/>DmCmd02 flat<br/>DmCmd03 disturbance"] --> comb
    comb -->|DmCmd| dm["DM / twin"]
```

**Twin** (`myAosStart` starts it, the default source):

```mermaid
flowchart LR
    subgraph twin["the twin: OOPAO, tmux myAosTwin"]
        atm["atmosphere<br/>r0, wind, phase screen"] --> tel["telescope"] --> dm["DM<br/>dm.map actuators"]
        dm --> wfs["WFS<br/>pyramid or Shack-Hartmann"]
        dm --> sci["science camera<br/>(PSF)"]
    end
    subgraph pipe["the pipeline: myAosStart"]
        chain["WFS front -> I2M -> integrator<br/>-> M2A -> DM channels combiner"]
    end
    wfs -->|WfsRaw| chain
    chain -->|DmCmd| dm
    sci -->|SciImg| guis["GUIs: myAosCtrl.py ..."]
    ctrl["myAosTwinCtrl.py<br/>myAosTwinSetAtm.py"] -->|"TwinAtmEnable, TwinAtmR0,<br/>TwinAtmWind, TwinAtmSeed"| atm
    twin -.->|"KL basis at start<br/>(when M2A is zero)"| m2a["M2A"]
```

One step per DM command: the twin waits for the pipeline's answer to its last frame
(`DmCmd`), advances the turbulence, propagates, and writes the next `WfsRaw` and `SciImg`:
the loop runs as fast as the pipeline and OOPAO allow, with one frame of delay, as a bench.

(the shared memories are `/tmp/<name><shown name>.im.shm`)

### Processing modes

`<name>PipelineConfig.py` is the one description of the chain. `<name>Start`
runs it, on the same shared memories, in four ways:

| `<name>Start` option | How it runs |
|---|---|
| *(none)*, `--cpu-pipeline` | the whole chain, combiner included, in one `daoCpuPipeline` process: one thread, no wake-up between stages |
| `--separate` | one process per stage, on the CPU (`--i2m-device gpu:N`, `--m2a-device gpu:N`: an MVM on GPU N, `daoMvMGPU`) |
| `--gpu-pipeline N` | the chain in one `daoGpuPipeline` process on GPU N: one CUDA graph per frame |
| `--gpu-shm N` | the GPU stages, one process per stage (to time them one by one) |

Each real-time process gets a CPU of its own (daoTools' `daoRtPin`); the twin
and the GUIs keep off those CPUs. See the project README for every option.


## Editing the templates

The files use the literal tokens `__NAME__` and `__NAME_TITLE__`, replaced by
the project name in every file and file name (`gitignore` becomes `.gitignore`).
Keep them generic: no project name, and a WFS-specific parameter is read from the
YAML configuration at run time rather than added as a new token. What differs
between WFS types goes in `<type>/apps/__NAME__Wfs.py`; a file of `<type>/`
replaces the `common/` one of the same name. `waf install` of daoTools installs
this folder in `$DAOROOT/share/daoTools/templates`, where `daoNewPipeline.py`
finds it (or set `DAO_PIPELINE_TEMPLATES`). `tests/test_daoNewPipeline.py`
generates both pipelines and checks them.
