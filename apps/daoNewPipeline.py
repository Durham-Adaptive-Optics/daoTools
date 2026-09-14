#!/usr/bin/env python3
"""
daoNewPipeline.py — generate a baseline AO RTC pipeline project.

Reads a small YAML description of a WFS (pyramid or Shack-Hartmann) and a DM,
then stamps out one of the skeletons in ``daoTools/templates/`` into a new
self-contained project folder (wscript, apps/, scripts/, gui/, config/,
README.md, .gitignore) that follows the same layout as rama, redwoods,
daoPapyrus and daoMiniMatto — ready to ``git init`` and commit.

The generated pipeline is wired end-to-end using only the generic daoTools
binaries (daoClock, daoRandImageU16Write, daoCalIntensityNorm or
daoComputeCentroids.py, daoMvM, daoLeakyIntegrator) so it runs immediately in
simulation, with zero-filled I2M/M2A placeholders. Everything
instrument-specific (real cameras, calibration, custom controllers) is left
for you to add on top of this baseline.

With --twin it also stamps out the OOPAO numerical-twin project (templates/twin)
into <output>Twin: a pure-OOPAO bench simulator that reads DM commands and
writes the WFS image over DAO shared memory, with a turbulence emulator.

Usage:
    daoNewPipeline.py myConfig.yaml [-o OUTPUT_DIR] [--twin] [--git-init]
    daoNewPipeline.py --example pyramid > myConfig.yaml
    daoNewPipeline.py --example shack_hartmann > myConfig.yaml
"""

import argparse
import os
import re
import shutil
import stat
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
  name: myWfs         # project name -> myWfsStart, myWfsCreateShm.py, ...
                      # overridden by 'daoNewPipeline.py -o <dir>' or '--name'

wfs:
  type: pyramid       # pyramid | shack_hartmann
  sizeX: 256
  sizeY: 256
  nSignal: 4096       # number of valid pixels used for the WFS signal
  nModes: 100

dm:
  nActuators: 97

loop:
  gain: 0.3
  leak: 0.999
""",
    "shack_hartmann": """\
project:
  name: myWfs         # project name -> myWfsStart, myWfsCreateShm.py, ...
                      # overridden by 'daoNewPipeline.py -o <dir>' or '--name'

wfs:
  type: shack_hartmann
  nbSuba: 16           # subapertures per side
  subaSize: 16         # pixels per subaperture (WFS image is nbSuba*subaSize square)
  nModes: 100

dm:
  nActuators: 97

loop:
  gain: 0.3
  leak: 0.999
""",
}


def findTemplatesDir():
    """Locate the templates/ directory in the dev tree or an install prefix."""
    here = os.path.dirname(os.path.realpath(__file__))
    candidates = [
        os.getenv("DAO_PIPELINE_TEMPLATES"),
        os.path.join(here, "..", "templates"),
        os.path.join(os.getenv("DAOROOT", ""), "share", "daoTools", "templates"),
        os.path.join(sys.prefix, "share", "daoTools", "templates"),
    ]
    for c in candidates:
        if c and os.path.isdir(os.path.join(c, "pyramid")):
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

    resolved = {
        "project": {"name": name},
        "wfs": {"type": wfsType, "nModes": cfg["wfs"]["nModes"]},
        "dm": {"nActuators": nAct, "map": [list(map(int, row)) for row in dmMap]},
        "loop": {"gain": cfg["loop"]["gain"], "leak": cfg["loop"]["leak"]},
        "sci": {
            "pixels": cfg.get("sci", {}).get("pixels", 256),
            "psfSampling": cfg.get("sci", {}).get("psfSampling", 4),
        },
    }

    if wfsType == "pyramid":
        resolved["wfs"]["sizeX"] = cfg["wfs"]["sizeX"]
        resolved["wfs"]["sizeY"] = cfg["wfs"]["sizeY"]
        resolved["wfs"]["nSignal"] = cfg["wfs"]["nSignal"]
    else:
        nbSuba = cfg["wfs"]["nbSuba"]
        subaSize = cfg["wfs"]["subaSize"]
        resolved["wfs"]["nbSuba"] = nbSuba
        resolved["wfs"]["subaSize"] = subaSize
        # derived — recomputed here so the two fields above stay the source of truth
        resolved["wfs"]["sizeX"] = nbSuba * subaSize
        resolved["wfs"]["sizeY"] = nbSuba * subaSize
        resolved["wfs"]["nSignal"] = 2 * nbSuba * nbSuba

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


def writeConfig(outputDir, basename, cfg):
    path = os.path.join(outputDir, "config", f"{basename}.yaml")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False, default_flow_style=None)
    for stale in ("__NAME__.yaml", "__NAME__Twin.yaml"):
        p = os.path.join(outputDir, "config", stale)
        if os.path.exists(p) and p != path:
            os.remove(p)


def gitInitCommit(outputDir, message):
    subprocess.run(["git", "init", "-q", outputDir], check=True)
    subprocess.run(["git", "-C", outputDir, "add", "-A"], check=True)
    subprocess.run(["git", "-C", outputDir, "commit", "-q", "-m", message], check=True)


def generatePipeline(cfg, outputDir, templatesDir, gitInit):
    name = cfg["project"]["name"]
    stampDir(os.path.join(templatesDir, cfg["wfs"]["type"]), outputDir, name)
    writeConfig(outputDir, name, cfg)          # resolved config wins over placeholder
    if gitInit:
        gitInitCommit(outputDir, f"Initial {cfg['wfs']['type']} pipeline scaffold from daoNewPipeline.py")


def generateTwin(cfg, outputDir, templatesDir, gitInit):
    name = cfg["project"]["name"]
    stampDir(os.path.join(templatesDir, "twin"), outputDir, name)

    # twin config = template's sim/atm defaults + the pipeline's resolved wfs/dm
    with open(os.path.join(templatesDir, "twin", "config", "__NAME__Twin.yaml")) as f:
        twinCfg = yaml.safe_load(substitute(f.read(), name))
    twinCfg["project"] = dict(cfg["project"])
    twinCfg["wfs"] = dict(cfg["wfs"])
    twinCfg["dm"] = dict(cfg["dm"])
    twinCfg["sci"] = dict(cfg["sci"])
    writeConfig(outputDir, f"{name}Twin", twinCfg)
    if gitInit:
        gitInitCommit(outputDir, f"Initial {cfg['wfs']['type']} OOPAO twin scaffold from daoNewPipeline.py")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("config", nargs="?", help="YAML pipeline description")
    parser.add_argument("-o", "--output", help="output directory (its basename is the project name unless --name is given)")
    parser.add_argument("--name", help="project name (overrides -o basename and config project.name)")
    parser.add_argument("--twin", action="store_true",
                        help="also generate the OOPAO numerical-twin project (<output>Twin)")
    parser.add_argument("--twin-output", help="twin output directory (default: <output>Twin)")
    parser.add_argument("--git-init", action="store_true",
                        help="run 'git init' and make an initial commit in each output dir")
    parser.add_argument("--example", choices=sorted(EXAMPLES),
                        help="print an example YAML config and exit")
    args = parser.parse_args()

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
    twinDir = args.twin_output or (outputDir.rstrip("/") + "Twin")

    for d in [outputDir] + ([twinDir] if args.twin else []):
        if os.path.exists(d) and os.listdir(d):
            sys.exit(f"error: output directory '{d}' already exists and is not empty")

    generatePipeline(cfg, outputDir, templatesDir, args.git_init)
    print(f"Generated '{outputDir}' ({cfg['wfs']['type']} baseline).")
    print(f"  cd {outputDir} && waf configure --prefix=$DAOROOT && waf && waf install")
    print(f"  {cfg['project']['name']}Start")

    if args.twin:
        generateTwin(cfg, twinDir, templatesDir, args.git_init)
        print(f"Generated '{twinDir}' (OOPAO twin).")
        print(f"  cd {twinDir} && waf configure --prefix=$DAOROOT && waf && waf install")
        print(f"  {cfg['project']['name']}Start -sim && {cfg['project']['name']}TwinStart")


if __name__ == "__main__":
    main()
