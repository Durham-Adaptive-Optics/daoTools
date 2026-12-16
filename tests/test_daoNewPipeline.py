'''
 # @ Description: Unit tests for daoNewPipeline.py — the pipeline scaffolder.
 #   Generates both WFS-type baselines into a tmp dir and checks the file set,
 #   the placeholder substitution and the syntax of every generated file.
'''

import os
import py_compile
import subprocess
import sys

import pytest
import yaml

_APP_SRC = os.path.join(os.path.dirname(__file__), "..", "apps", "pipeline", "daoNewPipeline.py")
# run the in-tree source if present, otherwise the installed command
APP = [sys.executable, _APP_SRC] if os.path.exists(_APP_SRC) else ["daoNewPipeline.py"]

EXPECTED = {
    "wscript",
    ".gitignore",
    "README.md",
    "apps/wscript_build",
    "apps/{name}CreateShm.py",
    "apps/{name}Calibrate.py",
    "apps/{name}ComputeCM.py",
    "apps/{name}CloseLoop.py",
    "apps/{name}OpenLoop.py",
    "apps/{name}SetLoopGain.py",
    "apps/{name}SetLoopLeak.py",
    "apps/{name}Flat.py",
    "apps/{name}Ref.py",
    "apps/{name}TakeBg.py",
    "apps/{name}SetCam.py",
    "apps/{name}ModulateDM.py",
    "apps/{name}PipelineConfig.py",
    "apps/{name}ValidPix.py",
    "apps/{name}Paths.py",
    "apps/{name}Wfs.py",
    "gui/{name}Ctrl.py",
    "gui/{name}CalibrateCtrl.py",
    "gui/{name}DmCtrl.py",
    "gui/{name}LaunchPad.py",
    "scripts/{name}",
    "scripts/{name}Start",
    "scripts/{name}Stop",
    "config/{name}.yaml",
}

EXPECTED_TWIN = {                  # in the project's twin/, installed with it
    "twin/wscript",
    "twin/README.md",
    "twin/apps/{name}Twin.py",
    "twin/apps/{name}TwinModel.py",
    "twin/apps/{name}TwinItf.py",
    "twin/apps/{name}TwinSetAtm.py",
    "twin/apps/{name}TwinLoadM2A.py",
    "twin/gui/{name}TwinCtrl.py",
    "twin/scripts/{name}TwinStart",
    "twin/scripts/{name}TwinStop",
    "twin/config/{name}Twin.yaml",
}


def _check_generated(outDir, expected, name):
    files = _fileset(outDir)
    assert files == {p.format(name=name) for p in expected}
    for rel in files:
        text = (outDir / rel).read_text(errors="ignore")
        assert "__NAME__" not in text and "__NAME_TITLE__" not in text
        full = str(outDir / rel)
        if rel.endswith(".py"):
            py_compile.compile(full, doraise=True)
        elif rel.startswith("scripts/"):
            subprocess.run(["bash", "-n", full], check=True)


def _fileset(root):
    out = set()
    for base, _dirs, files in os.walk(root):
        for f in files:
            out.add(os.path.relpath(os.path.join(base, f), root))
    return out


@pytest.mark.parametrize("wfsType", ["pyramid", "shack_hartmann"])
def test_generate(wfsType, tmp_path):
    name = "unitWfs"
    cfgYaml = subprocess.run(
        [*APP, "--example", wfsType], capture_output=True, text=True, check=True
    ).stdout
    cfg = yaml.safe_load(cfgYaml)
    cfg["project"]["name"] = name
    cfgPath = tmp_path / "cfg.yaml"
    cfgPath.write_text(yaml.safe_dump(cfg))

    outDir = tmp_path / name
    subprocess.run([*APP, str(cfgPath), "-o", str(outDir), "--no-install"], check=True, stdin=subprocess.DEVNULL)

    _check_generated(outDir, EXPECTED | EXPECTED_TWIN, name)


    # start script: sources, processing modes; the chain comes from PipelineConfig
    start = (outDir / "scripts" / f"{name}Start").read_text()
    for tok in ("--random", "--sim", "--separate", "--i2m-device", "--cpu-pipeline",
                "--cpu-spin", "--cpu-workers", "--gpu-pipeline", "--gpu-shm", "--no-mps",
                "--no-pin", "daoRtPin", f"{name}PipelineConfig.py", 'MODE="${MODE:-cpu}"'):
        assert tok in start, tok
    pipelineConfig = (outDir / "apps" / f"{name}PipelineConfig.py").read_text()
    for tok in ("daoMvMGPU", "daoMvM -N 1", "daoCpuPipeline", "daoGpuPipeline",
                "daoShmCombiner", "daoLeakyIntegrator", "'keepPiston': True", "-P"):
        assert tok in pipelineConfig, tok
    createShm = (outDir / "apps" / f"{name}CreateShm.py").read_text()
    assert "DmCmd00" in createShm or "DmCmd{ch:02d}" in createShm
    assert "NB_DM_CHANNELS = 4" in createShm
    assert "gpu=args.gpu, mirror=True" in createShm         # GPU SHMs for the GPU modes
    for rel in _fileset(outDir):
        assert "semNb" not in (outDir / rel).read_text(errors="ignore"), rel

    # resolved config is self-consistent; the twin keeps only its optics and the
    # WFS type (its geometry comes from the pipeline's SHMs)
    resolved = yaml.safe_load((outDir / "config" / f"{name}.yaml").read_text())
    twin = yaml.safe_load((outDir / "twin" / "config" / f"{name}Twin.yaml").read_text())
    assert resolved["wfs"]["type"] == wfsType
    assert twin["wfs"] == {"type": wfsType} and "dm" not in twin
    assert "atm" in twin and "sim" in twin
    assert twin["atm"]["enable"] is False                     # turbulence off by default

    # default DM97 map: 97 valid actuators, matches nActuators
    dmMap = resolved["dm"]["map"]
    assert sum(sum(r) for r in dmMap) == resolved["dm"]["nActuators"] == 97
    assert "SciImg" in createShm and "DmMap" in createShm
    wfsModule = (outDir / "apps" / f"{name}Wfs.py").read_text()
    assert f"TYPE = '{wfsType}'" in wfsModule
    if wfsType == "shack_hartmann":
        nb, ss = resolved["wfs"]["nbSuba"], resolved["wfs"]["subaSize"]
        assert resolved["wfs"]["sizeX"] == nb * ss
        for key in ("obstruction", "lightRatio", "threshold", "minFlux"):
            assert key in resolved["wfs"]
        assert "centroidRelativeRef" in wfsModule
    else:
        assert "calIntensityNorm" in wfsModule
        assert "nSignal" not in resolved["wfs"]                 # from the valid pixels
        for key in ("pupilDiameter", "pupilSeparation", "pupilMargin"):  # the default Pup
            assert key in resolved["wfs"]


def test_pipeline_config(tmp_path):
    """The pyramid's processes and pipeline configuration (no SHM needed)."""
    name = "unitPyr"
    cfgPath = tmp_path / "cfg.yaml"
    cfgPath.write_text(subprocess.run([*APP, "--example", "pyramid"],
                                      capture_output=True, text=True, check=True).stdout)
    outDir = tmp_path / name
    subprocess.run([*APP, str(cfgPath), "-o", str(outDir), "--no-install"], check=True, stdin=subprocess.DEVNULL)
    env = dict(os.environ, DAODATA=str(outDir))           # config/<name>.yaml is there
    script = str(outDir / "apps" / f"{name}PipelineConfig.py")

    def run(*args):
        out = subprocess.run([sys.executable, script, *args], env=env,
                             capture_output=True, text=True, check=True).stdout
        return [line.split("\t") for line in out.splitlines()]

    # one process per stage, the combiner last
    sep = run("separate")
    assert [l[0] for l in sep] == [f"{name}_2_EXTRACT", f"{name}_3_I2M", f"{name}_4_LOOP",
                                  f"{name}_5_M2A", f"{name}_6_COMBINER"]
    assert sep[0][3].startswith("daoCalIntensityNorm -S")
    assert sep[1][3].startswith("daoMvM -N 1 -S") and sep[2][3].endswith("-P -L")
    assert sep[4][3] == f"daoShmCombiner -S /tmp/{name}DmCmd.im.shm 4 -L"

    # daoCpuPipeline: the whole chain in one process, combiner included
    cpu = run("cpu", "--spin", "--workers", "4,6", "-o", str(tmp_path / "c.yaml"))
    assert cpu == [[f"{name}_PIPELINE", "extract", "rt",
                    f"daoCpuPipeline -c {tmp_path / 'c.yaml'} -W -w 4,6 -L"]]
    conf = yaml.safe_load((tmp_path / "c.yaml").read_text())
    assert "device" not in conf and conf["blasThreads"] == 1
    assert conf["trigger"]["shm"] == f"/tmp/{name}WfsRaw.im.shm"
    assert [list(st)[0] for st in conf["stages"]] == ["calIntensityNorm", "mvm",
                                                     "leakyIntegrator", "mvm", "combine"]
    assert conf["stages"][2]["leakyIntegrator"]["keepPiston"] is True
    assert conf["stages"][4]["combine"]["channels"][-1] == f"/tmp/{name}DmCmd03.im.shm"


def test_oopao_missing(tmp_path):
    """No OOPAO: --twin still generates, says how to install it, installs nothing."""
    fakeBin = tmp_path / "bin"
    fakeBin.mkdir()
    shim = fakeBin / "python3"                    # a python3 without site-packages: no OOPAO
    shim.write_text(f"#!/bin/sh\nexec {sys.executable} -S \"$@\"\n")
    shim.chmod(0o755)
    cfgPath = tmp_path / "cfg.yaml"
    cfgPath.write_text(subprocess.run([*APP, "--example", "pyramid"],
                                      capture_output=True, text=True, check=True).stdout)
    env = dict(os.environ, PATH=f"{fakeBin}:{os.environ['PATH']}")
    out = subprocess.run([*APP, str(cfgPath), "-o", str(tmp_path / "p"), "--no-install"],
                         env=env, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL).stdout
    assert "not importable by python3" in out
    assert "-m pip install --user oopao" in out or "-m pip install oopao" in out
    assert "git+https://github.com/cheritier/OOPAO.git" in out
    assert "Install it now?" not in out and "+ " not in out        # nothing asked, nothing run
    assert (tmp_path / "p" / "twin" / "scripts" / "pTwinStart").exists()
    # the twin's start script refuses, and says how to install
    r = subprocess.run(["bash", str(tmp_path / "p" / "twin" / "scripts" / "pTwinStart"), "--check"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "python3 -m pip install oopao" in r.stderr

    r = subprocess.run([*APP, str(cfgPath), "-o", str(tmp_path / "q"),
                        "--no-install", "--install-oopao", "pypi"], capture_output=True, text=True)
    assert r.returncode != 0 and "exclusive" in r.stderr


def test_no_project_names():
    """The templates and the generator stay generic."""
    root = os.path.join(os.path.dirname(__file__), "..")
    if not os.path.isdir(os.path.join(root, "templates")):
        pytest.skip("not in the source tree")
    words = ("rama", "redwoods", "papyrus", "matto", "pcpb", "feelings")
    paths = [os.path.join(root, "apps", "pipeline", "daoNewPipeline.py")]
    for base, _dirs, files in os.walk(os.path.join(root, "templates")):
        paths += [os.path.join(base, f) for f in files if not f.endswith(".pyc")]
    for p in paths:
        text = open(p, errors="ignore").read().lower()
        for w in words:
            assert w not in text, f"{w} in {p}"


def test_refuses_nonempty_output(tmp_path):
    cfgPath = tmp_path / "cfg.yaml"
    cfgPath.write_text(
        subprocess.run([*APP, "--example", "pyramid"],
                       capture_output=True, text=True, check=True).stdout
    )
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "keep.txt").write_text("x")
    r = subprocess.run([*APP, str(cfgPath), "-o", str(tmp_path / "out")])
    assert r.returncode != 0
