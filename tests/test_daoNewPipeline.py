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

    # start script exposes the -random / -sim / -g options and the DM combiner
    start = (outDir / "scripts" / f"{name}Start").read_text()
    for tok in ("-random", "-sim", "-g", "daoMvMGPU", "daoShmCombiner", f"{name}DmCmd00"):
        assert tok in start
    createShm = (outDir / "apps" / f"{name}CreateShm.py").read_text()
    assert f"{name}DmCmd00" in createShm and f"{name}DmCmd03" in createShm  # 4 channels
    assert "range(4)" in createShm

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
        assert resolved["wfs"]["nSignal"] == 2 * nb * nb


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
