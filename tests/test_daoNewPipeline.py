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

_APP_SRC = os.path.join(os.path.dirname(__file__), "..", "apps", "daoNewPipeline.py")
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
    "gui/{name}Ctrl.py",
    "gui/{name}CalibrateCtrl.py",
    "gui/{name}DmCtrl.py",
    "scripts/{name}Start",
    "scripts/{name}Stop",
    "config/{name}.yaml",
}

EXPECTED_TWIN = {
    "wscript",
    ".gitignore",
    "README.md",
    "apps/wscript_build",
    "apps/{name}Twin.py",
    "apps/{name}TwinModel.py",
    "apps/{name}TwinItf.py",
    "apps/{name}TwinSetAtm.py",
    "apps/{name}TwinLoadM2A.py",
    "scripts/{name}TwinStart",
    "scripts/{name}TwinStop",
    "config/{name}Twin.yaml",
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
    subprocess.run([*APP, str(cfgPath), "-o", str(outDir), "--twin"], check=True)

    _check_generated(outDir, EXPECTED, name)
    _check_generated(tmp_path / (name + "Twin"), EXPECTED_TWIN, name)

    # start script: sources, processing modes, the DM combiner; no fixed semaphore
    start = (outDir / "scripts" / f"{name}Start").read_text()
    for tok in ("--random", "--sim", "--i2m-device", "--cpu-pipeline", "--cpu-spin",
                "--cpu-workers", "--gpu-pipeline", "--gpu-shm", "--no-mps", "--no-pin",
                "daoMvMGPU", "daoCpuPipeline", "daoGpuPipeline", "daoRtPin",
                "daoShmCombiner", f"{name}DmCmd00", "daoMvM -N 1"):
        assert tok in start, tok
    assert " -s 1" not in start and " -s 2" not in start
    # the integrator on the modes keeps their mean (-P, keepPiston)
    assert "daoLeakyIntegrator" in start and " -P -L" in start
    pipelineConfig = (outDir / "apps" / f"{name}PipelineConfig.py").read_text()
    assert "'keepPiston': True" in pipelineConfig
    createShm = (outDir / "apps" / f"{name}CreateShm.py").read_text()
    assert f"{name}DmCmd00" in createShm and "NB_DM_CHANNELS = 4" in createShm
    assert "gpu=args.gpu, mirror=True" in createShm         # GPU SHMs for the GPU modes
    for rel in _fileset(outDir) | {"../" + name + "Twin/" + r for r in _fileset(tmp_path / (name + "Twin"))}:
        assert "semNb" not in (outDir / rel).read_text(errors="ignore"), rel

    # resolved config is self-consistent, and the twin inherits wfs/dm/sci
    resolved = yaml.safe_load((outDir / "config" / f"{name}.yaml").read_text())
    twin = yaml.safe_load((tmp_path / (name + "Twin") / "config" / f"{name}Twin.yaml").read_text())
    assert resolved["wfs"]["type"] == wfsType
    assert twin["wfs"] == resolved["wfs"] and twin["dm"] == resolved["dm"]
    assert "atm" in twin and "sim" in twin
    assert twin["atm"]["enable"] is False                     # turbulence off by default

    # default DM97 map: 97 valid actuators, matches nActuators
    dmMap = resolved["dm"]["map"]
    assert sum(sum(r) for r in dmMap) == resolved["dm"]["nActuators"] == 97
    assert f"{name}SciImg" in createShm and f"{name}DmMap" in createShm
    if wfsType == "shack_hartmann":
        nb, ss = resolved["wfs"]["nbSuba"], resolved["wfs"]["subaSize"]
        assert resolved["wfs"]["sizeX"] == nb * ss
        for key in ("obstruction", "lightRatio", "threshold", "minFlux"):
            assert key in resolved["wfs"]
        assert "daoComputeCentroidRelativeRef" in start
    else:
        assert "daoCalIntensityNorm" in start
        assert "nSignal" not in resolved["wfs"]                 # from the valid pixels


def test_pipeline_config(tmp_path):
    """The pyramid's CPU / GPU pipeline configurations (no SHM needed)."""
    name = "unitPyr"
    cfgPath = tmp_path / "cfg.yaml"
    cfgPath.write_text(subprocess.run([*APP, "--example", "pyramid"],
                                      capture_output=True, text=True, check=True).stdout)
    outDir = tmp_path / name
    subprocess.run([*APP, str(cfgPath), "-o", str(outDir)], check=True)
    env = dict(os.environ, DAODATA=str(outDir))           # config/<name>.yaml is there
    script = str(outDir / "apps" / f"{name}PipelineConfig.py")

    gpu = subprocess.run([sys.executable, script, "--gpu", str(tmp_path / "g.yaml")],
                         env=env, capture_output=True, text=True, check=True).stdout.split("\n")
    conf = yaml.safe_load((tmp_path / "g.yaml").read_text())
    assert conf["device"] == 0 and conf["trigger"]["shm"] == f"/tmp/{name}WfsRaw.im.shm"
    assert [list(st)[0] for st in conf["stages"]] == ["calIntensityNorm", "mvm",
                                                     "leakyIntegrator", "mvm"]
    assert gpu[0].split() == [f"{name}_2_EXTRACT", "extract", "0"]
    assert conf["stages"][2]["leakyIntegrator"]["keepPiston"] is True

    subprocess.run([sys.executable, script, "--cpu", str(tmp_path / "c.yaml")],
                   env=env, check=True, capture_output=True)
    conf = yaml.safe_load((tmp_path / "c.yaml").read_text())
    # daoCpuPipeline has no calIntensityNorm: the chain starts at the I2M
    assert "device" not in conf and conf["trigger"]["shm"] == f"/tmp/{name}WfsSignal.im.shm"
    assert [list(st)[0] for st in conf["stages"]] == ["mvm", "leakyIntegrator", "mvm"]


def test_no_project_names():
    """The templates and the generator stay generic."""
    root = os.path.join(os.path.dirname(__file__), "..")
    if not os.path.isdir(os.path.join(root, "templates")):
        pytest.skip("not in the source tree")
    words = ("rama", "redwoods", "papyrus", "matto", "pcpb", "feelings")
    paths = [os.path.join(root, "apps", "daoNewPipeline.py")]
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
