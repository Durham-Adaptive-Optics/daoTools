#!/usr/bin/env python3
"""
daoNewPipeline.py — generate a baseline AO real-time pipeline project.

Reads a small YAML description of a WFS (pyramid or Shack-Hartmann) and a DM and
stamps out one of the skeletons in ``daoTools/templates/`` into a new,
self-contained project folder (wscript, apps/, scripts/, gui/, config/,
README.md, .gitignore), ready to ``git init`` and commit.

The pipeline is made of generic daoTools programs only, so it runs at once in
simulation:

    pyramid         daoCalIntensityNorm -> daoMvM (I2M) -> daoLeakyIntegrator
                    -> daoMvM (M2A) -> daoShmCombiner
    Shack-Hartmann  daoPixelCalibrate -> daoComputeCentroidRelativeRef
                    -> daoMvM (I2M) -> daoLeakyIntegrator -> daoMvM (M2A)
                    -> daoShmCombiner

Its start script runs the chain as one daoCpuPipeline process (the default), as
one process per stage (each MVM on the CPU or a GPU), or on a GPU with
daoGpuPipeline (one CUDA graph per frame, or one process per stage), with each
real-time process pinned to a CPU of its own. Calibration tools (background,
reference, valid pixels or sub-apertures, interaction matrix) and PyQt GUIs come
with it. I2M starts at zero; everything instrument-specific (cameras, DM
drivers, custom controllers) is left to add on top. The project is
templates/common, then templates/<wfs type> over it.

The project includes the OOPAO numerical twin (templates/twin, in <output>/twin,
installed with the project; --no-twin: without it): a bench simulator that reads
the DM command and writes the WFS and science images over DAO shared memory,
with a turbulence emulator.

The twin needs OOPAO (installed apart): when python3 cannot import it, the
generator says how to install it and, in a terminal, offers to (PyPI, or GitHub
for the latest code); --install-oopao pypi|github installs it without asking,
--no-install never offers. Nothing is installed without one or the other.

Usage:
    daoNewPipeline.py --example shack_hartmann > myAos.yaml      # or --example pyramid
    daoNewPipeline.py myAos.yaml -o ~/dev/myAos [--no-twin] [--git-init]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

import yaml

WFS_TYPES = ("pyramid", "shack_hartmann")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")

# ALPAO DM97-15 actuator map (11x11, 97 valid actuators). Used as the default
# dm.map when the config does not give one. Other ALPAO maps (DM192, DM468,
# DM820, ...) can be dropped into dm.map by hand.
DM97_MAP = [[int(c) for c in row] for row in (
    "00011111000",
    "00111111100",
    "01111111110",
    "11111111111",
    "11111111111",
    "11111111111",
    "11111111111",
    "11111111111",
    "01111111110",
    "00111111100",
    "00011111000",
)]

EXAMPLES = {
    "pyramid": """\
project:
  name: myAos         # project name -> myAosStart, myAosCreateShm.py, ...
                      # overridden by 'daoNewPipeline.py -o <dir>' or '--name'

wfs:
  type: pyramid       # pyramid | shack_hartmann
  sizeX: 128          # frame width (pixels)
  sizeY: 128          # frame height (pixels)
  nModes: 80          # modes reconstructed (columns of M2A), fewer than the actuators
  pupilDiameter: 32   # the 4 pupil images: diameter (pixels; null: the whole frame is Pup)
  pupilSeparation: 34 # distance between their centres (pixels), around the frame centre
  pupilMargin: 2      # Pup, the pixels of the signal: the discs widened by this (pixels)
  # Illum, the illuminated pixels inside Pup, is measured by myAosValidPix.py
  # (until then: the discs); myAosValidPix.py --pup measures Pup too

dm:
  nActuators: 97      # dm.map gives their layout (default: ALPAO DM97-15)

loop:
  rateHz: 500         # frame rate of the --random source
  gain: 0.3
  leak: 0.999

cameras:              # each camera's control GUI (fps, gain...), opened by the control GUI's
  wfs:                # "camera control" button; empty: the button is greyed
    ctrl: ""          # e.g. "myCameraCtrl.py --shm /tmp/myAosWfsRaw.im.shm"
  sci:
    ctrl: ""
""",
    "shack_hartmann": """\
project:
  name: myAos         # project name -> myAosStart, myAosCreateShm.py, ...
                      # overridden by 'daoNewPipeline.py -o <dir>' or '--name'

wfs:
  type: shack_hartmann
  nbSuba: 16          # sub-apertures across (the frame is nbSuba*subaSize square)
  subaSize: 8         # pixels per sub-aperture
  nModes: 80          # modes reconstructed (columns of M2A), fewer than the actuators
  obstruction: 0.0    # central obstruction (fraction of the diameter)
  lightRatio: 0.5     # a sub-aperture is valid with this fraction inside the pupil
                      # (or measured with myAosValidPix.py)
  threshold: 0.1      # centroider threshold, fraction of each spot's maximum
  minFlux: 0.0        # sub-apertures with less flux give slopes (0, 0)

dm:
  nActuators: 97      # dm.map gives their layout (default: ALPAO DM97-15)

loop:
  rateHz: 500         # frame rate of the --random source
  gain: 0.3
  leak: 0.999

cameras:              # each camera's control GUI (fps, gain...), opened by the control GUI's
  wfs:                # "camera control" button; empty: the button is greyed
    ctrl: ""          # e.g. "myCameraCtrl.py --shm /tmp/myAosWfsRaw.im.shm"
  sci:
    ctrl: ""
""",
}


def findTemplatesDir():
    """Locate the templates/ directory in the dev tree or an install prefix."""
    here = os.path.dirname(os.path.realpath(__file__))
    candidates = [
        os.getenv("DAO_PIPELINE_TEMPLATES"),
        os.path.join(here, "..", "..", "templates"),          # the source tree (apps/pipeline/)
        os.path.join(os.getenv("DAOROOT", ""), "share", "daoTools", "templates"),
        os.path.join(sys.prefix, "share", "daoTools", "templates"),
    ]
    for c in candidates:
        if c and os.path.isdir(os.path.join(c, "common")):
            return os.path.realpath(c)
    sys.exit("error: could not locate pipeline templates (set DAO_PIPELINE_TEMPLATES)")


def resolveName(args, rawCfg):
    """Project name: --name  >  basename of -o  >  config project.name."""
    if args.name:
        return args.name
    if args.output:
        return os.path.basename(os.path.normpath(args.output))
    try:
        return rawCfg["project"]["name"]
    except (KeyError, TypeError):
        sys.exit("error: no project name — pass --name, -o <dir>, or set project.name")


def loadConfig(cfg, name):
    wfsType = cfg["wfs"]["type"]
    if wfsType not in WFS_TYPES:
        raise ValueError(f"wfs.type must be one of {WFS_TYPES}, got '{wfsType}'")

    dmMap = cfg["dm"].get("map") or DM97_MAP
    nAct = cfg["dm"]["nActuators"]
    nValid = sum(sum(row) for row in dmMap)
    if nValid != nAct:
        print(f"warning: dm.map has {nValid} valid actuators but dm.nActuators={nAct}")

    loopCfg = cfg.get("loop", {})
    resolved = {
        "project": {"name": name},
        "wfs": {"type": wfsType, "nModes": cfg["wfs"]["nModes"]},
        "dm": {"nActuators": nAct, "map": [list(map(int, row)) for row in dmMap]},
        "loop": {"rateHz": loopCfg.get("rateHz", 500),
                 "gain": loopCfg.get("gain", 0.3), "leak": loopCfg.get("leak", 0.999)},
        "sci": {"pixels": cfg.get("sci", {}).get("pixels", 256)},
        "cameras": {cam: {"ctrl": ((cfg.get("cameras") or {}).get(cam) or {}).get("ctrl") or ""}
                    for cam in ("wfs", "sci")},
    }

    if wfsType == "pyramid":
        # the signal size follows the valid pixels (myAosValidPix.py), not the config
        resolved["wfs"]["sizeX"] = cfg["wfs"]["sizeX"]
        resolved["wfs"]["sizeY"] = cfg["wfs"]["sizeY"]
        for key, default in (("pupilDiameter", None), ("pupilSeparation", None), ("pupilMargin", 2)):
            resolved["wfs"][key] = cfg["wfs"].get(key, default)
    else:
        w = cfg["wfs"]
        nbSuba, subaSize = w["nbSuba"], w["subaSize"]
        if subaSize < 3:
            raise ValueError("wfs.subaSize must be at least 3 pixels")
        resolved["wfs"].update({
            "nbSuba": nbSuba,
            "subaSize": subaSize,
            # derived: the frame is the sub-aperture grid
            "sizeX": nbSuba * subaSize,
            "sizeY": nbSuba * subaSize,
            "obstruction": w.get("obstruction", 0.0),
            "lightRatio": w.get("lightRatio", 0.5),
            "threshold": w.get("threshold", 0.1),
            "minFlux": w.get("minFlux", 0.0),
        })

    return resolved


def substitute(text, name):
    title = name[0].upper() + name[1:]
    return text.replace("__NAME_TITLE__", title).replace("__NAME__", name)


def stampDir(srcDir, outputDir, name):
    """Copy srcDir -> outputDir, substituting __NAME__ in every path and file."""
    for root, dirs, files in os.walk(srcDir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fname in files:
            if fname.endswith((".pyc", ".pyo")):
                continue
            srcPath = os.path.join(root, fname)
            relPath = os.path.relpath(srcPath, srcDir)
            if relPath == "gitignore":            # -> '.gitignore' in the project
                relPath = ".gitignore"
            dstPath = os.path.join(outputDir, substitute(relPath, name))

            os.makedirs(os.path.dirname(dstPath) or ".", exist_ok=True)
            with open(srcPath) as f:
                content = f.read()
            with open(dstPath, "w") as f:
                f.write(substitute(content, name))
            shutil.copymode(srcPath, dstPath)


def writeConfig(outputDir, basename, cfg, header):
    path = os.path.join(outputDir, "config", f"{basename}.yaml")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(header)
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)


def gitInitCommit(outputDir, message):
    subprocess.run(["git", "init", "-q", outputDir], check=True)
    subprocess.run(["git", "-C", outputDir, "add", "-A"], check=True)
    subprocess.run(["git", "-C", outputDir, "commit", "-q", "-m", message], check=True)


CONFIG_HEADER = """\
# {name} pipeline configuration, written by daoNewPipeline.py; each key is
# explained in 'daoNewPipeline.py --example {wfsType}'. waf install puts it in
# $DAODATA/config, where {name}CreateShm.py and {name}Start read it.

"""


def generatePipeline(cfg, outputDir, templatesDir, gitInit, twin=True):
    """templates/common, then templates/<wfs type> over it."""
    name = cfg["project"]["name"]
    wfsType = cfg["wfs"]["type"]
    stampDir(os.path.join(templatesDir, "common"), outputDir, name)
    stampDir(os.path.join(templatesDir, wfsType), outputDir, name)
    writeConfig(outputDir, name, cfg, CONFIG_HEADER.format(name=name, wfsType=wfsType))
    if twin:
        generateTwin(cfg, outputDir, templatesDir)
    if gitInit:
        gitInitCommit(outputDir, f"Initial {wfsType} pipeline scaffold from daoNewPipeline.py")


def generateTwin(cfg, outputDir, templatesDir):
    """templates/twin into <project>/twin: installed with the project (its wscript)."""
    name = cfg["project"]["name"]
    twinDir = os.path.join(outputDir, "twin")
    stampDir(os.path.join(templatesDir, "twin"), twinDir, name)
    # the template's config, its WFS type set (the geometry comes from the SHMs)
    path = os.path.join(twinDir, "config", f"{name}Twin.yaml")
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(re.sub(r"(?m)^(  type: )\w+", rf"\g<1>{cfg['wfs']['type']}", text, count=1))


# --- OOPAO, the twin's simulator: installed apart, by python3 -m pip (the python3
# the twin runs with), only when asked: a question in a terminal, or --install-oopao
OOPAO_SOURCES = {
    "pypi": "oopao",                                          # the release on PyPI
    "github": "git+https://github.com/cheritier/OOPAO.git",   # the latest code
}


def oopaoFound(python="python3"):
    """OOPAO importable by that python (found, not imported: no banner, no numba)."""
    probe = "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('OOPAO') else 1)"
    try:
        return subprocess.run([python, "-c", probe], capture_output=True).returncode == 0
    except OSError:
        return False


def oopaoInstallCommand(source="pypi", python="python3"):
    """python3 -m pip install <oopao>, with --user outside a virtualenv or conda env."""
    probe = ("import os, sys; print(int(sys.prefix != sys.base_prefix "
             "or bool(os.getenv('CONDA_PREFIX'))))")
    try:
        inEnv = subprocess.run([python, "-c", probe], capture_output=True,
                               text=True).stdout.strip() == "1"
    except OSError:
        inEnv = True
    return [python, "-m", "pip", "install"] + ([] if inEnv else ["--user"]) + [OOPAO_SOURCES[source]]


def ensureOopao(install, ask):
    """Say whether OOPAO is there; install it when install is a source, or when asked
    and the answer is yes. Returns True when OOPAO is found at the end."""
    if oopaoFound():
        print("OOPAO found (python3): the twin can run.")
        return True
    commands = {src: " ".join(oopaoInstallCommand(src)) for src in OOPAO_SOURCES}
    print("OOPAO, the twin's simulator, is not importable by python3. Install it with")
    width = max(map(len, commands.values()))
    print(f"  {commands['pypi']:{width}}  (PyPI release)")
    print(f"  {commands['github']:{width}}  (latest code)")
    source = install
    if source is None and ask and sys.stdin.isatty() and sys.stdout.isatty():
        answer = input("Install it now? [y = PyPI / g = GitHub / N] ").strip().lower()
        source = {"y": "pypi", "yes": "pypi", "g": "github", "github": "github"}.get(answer)
    if source is None:
        return False
    print("+ " + commands[source])
    if subprocess.run(oopaoInstallCommand(source)).returncode != 0 or not oopaoFound():
        print("OOPAO installation failed: install it by hand (commands above).")
        return False
    print("OOPAO installed.")
    return True


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("config", nargs="?", help="YAML pipeline description")
    parser.add_argument("-o", "--output", help="output directory (its basename is the project name unless --name is given)")
    parser.add_argument("--name", help="project name (overrides -o basename and config project.name)")
    parser.add_argument("--no-twin", action="store_true",
                        help="without the OOPAO numerical twin (default: in <output>/twin, installed with the project)")
    parser.add_argument("--twin", action="store_true", help=argparse.SUPPRESS)   # the default now
    parser.add_argument("--install-oopao", choices=sorted(OOPAO_SOURCES),
                        help="install OOPAO for the twin when missing, without asking, from PyPI "
                             "or from GitHub (cheritier/OOPAO)")
    parser.add_argument("--no-install", action="store_true",
                        help="never offer to install OOPAO, only say how")
    parser.add_argument("--git-init", action="store_true",
                        help="run 'git init' and make an initial commit in each output dir")
    parser.add_argument("--example", choices=sorted(EXAMPLES),
                        help="print an example YAML config and exit")
    args = parser.parse_args()
    if args.install_oopao and args.no_install:
        parser.error("--install-oopao and --no-install are exclusive")

    if args.example:
        sys.stdout.write(EXAMPLES[args.example])
        return

    if not args.config:
        parser.error("config is required unless --example is given")

    templatesDir = findTemplatesDir()
    with open(args.config) as f:
        rawCfg = yaml.safe_load(f)
    name = resolveName(args, rawCfg)
    if not NAME_RE.match(name):
        sys.exit(f"error: project name '{name}' must be a letter followed by letters/digits")
    cfg = loadConfig(rawCfg, name)
    outputDir = args.output or name
    if os.path.exists(outputDir) and os.listdir(outputDir):
        sys.exit(f"error: output directory '{outputDir}' already exists and is not empty")

    twin = not args.no_twin
    generatePipeline(cfg, outputDir, templatesDir, args.git_init, twin)
    name = cfg["project"]["name"]
    print(f"Generated '{outputDir}' ({cfg['wfs']['type']}{', with its OOPAO twin in twin/' if twin else ''}).")
    oopao = ensureOopao(args.install_oopao, ask=not args.no_install) if twin else False
    install = [(f"cd {outputDir}", ""),
               ("waf configure --prefix=$DAOROOT && waf install", "the pipeline" + (" and the twin" if twin else ""))]
    launch = [(f"{name}", "the launchpad: everything from buttons")]
    cli = []
    if twin:
        cli.append((f"{name}Start", "the pipeline, fed by the twin" + ("" if oopao else " (needs OOPAO, above)")))
    cli += [(f"{name}Start --random", "the pipeline on random frames: no optics, a benchmark"),
            (f"{name}Start --sim", f"the pipeline alone: a camera writes /tmp/{name}WfsRaw.im.shm"),
            (f"{name}Ctrl.py", "the control GUI"),
            (f"{name}Stop", "stop everything")]
    width = max(len(c) for c, _ in install + launch + cli)
    for title, steps in (("Install:", install), ("Then open the launchpad:", launch),
                         ("Or control by command line:", cli)):
        print(f"\n{title}")
        for c, comment in steps:
            print(f"  {c:{width}}  # {comment}" if comment else f"  {c}")


if __name__ == "__main__":
    main()
