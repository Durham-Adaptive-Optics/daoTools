# Pipeline templates

`daoNewPipeline.py` turns a short YAML description of a wavefront sensor and a
deformable mirror into a complete AO real-time pipeline project, built only from
generic daoTools programs. A generated project builds, installs and runs at once,
in simulation with the OOPAO twin or with random frames, and then on the bench
once a camera and a DM driver write and read its shared memories.

| Template | What it makes |
|---|---|
| `common/` | the pipeline, whatever the WFS: start / stop, shared memories, the real-time chain, calibration, loop, GUIs |
| `pyramid/` | over `common/`: what is pyramid (`__NAME__Wfs.py`: its shared memories and the front of the chain; reference, valid pixels, README) |
| `shack_hartmann/` | over `common/`: what is Shack-Hartmann (the same files) |
| `twin/` | the OOPAO numerical twin of either one: a bench simulator, with turbulence |

Each generated project has its own README with every script and its options;
the template READMEs are those files before the name substitution:
[pyramid](pyramid/README.md), [Shack-Hartmann](shack_hartmann/README.md),
[twin](twin/README.md).


## Generate a project

```bash
daoNewPipeline.py --example shack_hartmann > myWfs.yaml   # or --example pyramid; edit it
daoNewPipeline.py myWfs.yaml -o ~/dev/myWfs --twin        # ~/dev/myWfs and ~/dev/myWfsTwin
cd ~/dev/myWfs     && waf configure --prefix=$DAOROOT && waf && waf install
cd ~/dev/myWfsTwin && waf configure --prefix=$DAOROOT && waf && waf install
myWfsStart                                                # the pipeline, fed by the twin
myWfsCtrl.py                                              # the control GUI
```

The project name is the output folder's name (`myWfs` above): it prefixes every
script (`myWfsStart`, `myWfsCalibrate.py`...), shared memory (`/tmp/myWfsWfsRaw.im.shm`...)
and tmux session (`myWfs_3_CENTROID`...). `waf install` puts the scripts in
`$DAOROOT/bin` and the configuration in `$DAODATA/config`.

### `daoNewPipeline.py` options

```
daoNewPipeline.py [-h] [-o OUTPUT] [--name NAME] [--twin] [--twin-output DIR]
                  [--install-oopao {github,pypi}] [--no-install]
                  [--git-init] [--example {pyramid,shack_hartmann}] [config]
```

| Option | |
|---|---|
| `config` | the YAML description (start from `--example`) |
| `-o OUTPUT` | output folder; its name is the project name (default: `project.name` of the config, in the current folder) |
| `--name NAME` | project name, if it must differ from the folder's name |
| `--twin` | also generate the OOPAO twin project, in `<OUTPUT>Twin` |
| `--twin-output DIR` | the twin's folder instead |
| `--install-oopao pypi\|github` | with `--twin`: install OOPAO if python3 cannot import it, without asking: the PyPI release (`oopao`) or the latest code (GitHub, cheritier/OOPAO) |
| `--no-install` | with `--twin`: never offer to install OOPAO, only say how |
| `--git-init` | `git init` each generated folder and make a first commit |
| `--example TYPE` | print an example configuration and exit |
| `-h` | the help |

The output folder must not exist, or be empty.

**OOPAO.** The twin runs on [OOPAO](https://github.com/cheritier/OOPAO), installed
apart. With `--twin`, `daoNewPipeline.py` checks that `python3` (the one the twin
runs with) can import it. If not, it prints the two install commands
(`python3 -m pip install oopao`, or `... git+https://github.com/cheritier/OOPAO.git`;
`--user` outside a virtualenv or conda environment) and, in a terminal, asks
whether to run one. Nothing is installed without that answer or
`--install-oopao`. The twin's `waf configure` warns when OOPAO is missing,
`<name>TwinStart` refuses to start and says how to install it, and `<name>Start`
then falls back to `--random`.

### The configuration

```yaml
project:
  name: myWfs         # replaced by the -o folder's name or --name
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

A pyramid gives `sizeX` and `sizeY` (the frame) instead of the sub-aperture grid;
its valid pixels are measured later (`myWfsValidPix.py`). `sci.pixels`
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

**Twin**

```mermaid
flowchart LR
    dmcmd["DmCmd"] --> twin["OOPAO model<br/>telescope, atmosphere,<br/>DM, WFS, science camera"]
    twin -->|WfsRaw| pipe["the pipeline"]
    twin -->|SciImg| gui["GUIs"]
```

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
