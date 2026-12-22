"""
daoCpuPipeline -P (packet by packet) against daoCpuPipeline without -P.

The camera (this process) writes Shack-Hartmann frames line by line into an SHM with a
packet table. Two pipelines of the same stages read it, each with outputs of its own:
pixelCalibrate -> centroid -> mvm -> applyGain. Without -P every stage runs once the frame
is complete; with -P the first three take each packet as soon as it is there (the chain:
each reads the one before) and applyGain runs at the end of the frame. For every frame the
outputs must be the same: bit for bit for the calibrated image and the centroids, to the
order of the sums for the MVM (by column blocks with -P) and what follows it.

A second case puts a slice between centroid and mvm: the chain stops at the slice (it does
not work packet by packet), slice and mvm run at the end of the frame.

Needs daoBase with the packet table (SHM layout 3) and a daoTools build:

    PYTHONPATH=$DAOROOT/python python -m pytest tests/test_part_pipeline.py
"""
import os
import subprocess
import sys
import time

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.path.dirname(HERE), "build")
EXE = os.path.join(BUILD, "apps", "daoCpuPipeline")
DAOROOT = os.environ.get("DAOROOT", os.path.expanduser("~/DAOROOT"))
sys.path.insert(0, os.path.join(DAOROOT, "python"))
import daoShm as d  # noqa: E402

pytestmark = [
    pytest.mark.skipif(not os.path.isfile(EXE), reason="daoCpuPipeline not built"),
    pytest.mark.skipif(not hasattr(d.shm, "set_part_layout"), reason="daoBase without the packet table"),
]

BOX, NG, NACT, FRAMES = 8, 10, 24, 10
NX, NSUBA = BOX * NG, NG * NG


def spots(rng):
    y, x = np.mgrid[0:NX, 0:NX]
    img = np.full((NX, NX), 100.0)
    for s in range(NSUBA):
        cx = (s % NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        cy = (s // NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        img += 2000 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * 1.2 ** 2))
    return np.clip(img + rng.normal(0, 5, img.shape), 0, 65535).astype(np.uint16)


def config(p, inst, sliced):
    cent_out = p(f"cent{inst}")
    mvm_in = p(f"slopes{inst}") if sliced else cent_out
    slice_stage = f"  - slice: {{in: {cent_out}, out: {p(f'slopes{inst}')}}}\n" if sliced else ""
    return f"""trigger: {{shm: {p('im')}}}
stages:
  - pixelCalibrate: {{in: {p('im')}, ff: {p('ff')}, bg: {p('bg')}, out: {p(f'cal{inst}')}}}
  - centroid: {{in: {p(f'cal{inst}')}, ref: {p('ref')}, threshold: {p('thr')}, out: {cent_out}, subaSize: {BOX},
                nbSuba: {NSUBA}}}
{slice_stage}  - mvm: {{in: {mvm_in}, matrix: {p('M')}, out: {p(f'modes{inst}')}}}
  - applyGain: {{in: {p(f'modes{inst}')}, gain: {p('g')}, out: {p(f'modesG{inst}')}, modal: true}}
"""


@pytest.mark.parametrize("sliced", [False, True], ids=["chain", "chain-stops-at-slice"])
@pytest.mark.parametrize("spin", ["0", "-1"])
def test_pipeline_with_and_without_P(sliced, spin):
    tag = f"/tmp/tpp{os.getpid()}"
    rng = np.random.default_rng(5)
    c = (np.arange(NG) * BOX + BOX / 2 - 0.5).astype(np.float32)
    cx, cy = np.meshgrid(c, c)
    shm, paths = {}, {}

    def mk(name, a):
        paths[name] = f"{tag}{name}.im.shm"
        shm[name] = d.shm(paths[name], a)

    mk("im", np.zeros((NX, NX), np.uint16))
    mk("ff", (1 + 0.05 * rng.standard_normal((NX, NX))).astype(np.float32))
    mk("bg", np.full((NX, NX), 100, np.float32))
    mk("ref", np.concatenate([cx.ravel(), cy.ravel()])[:, None])
    mk("thr", np.full((1, 1), 150, np.float32))
    mk("M", (0.1 * rng.standard_normal((NACT, 2 * NSUBA))).astype(np.float32))
    mk("g", rng.uniform(0.5, 1.5, (NACT, 1)).astype(np.float32))
    for i in "AB":
        mk(f"cal{i}", np.zeros((NX, NX), np.float32))
        mk(f"cent{i}", np.zeros((3 * NSUBA, 1), np.float32))
        mk(f"slopes{i}", np.zeros((2 * NSUBA, 1), np.float32))
        mk(f"modes{i}", np.zeros((NACT, 1), np.float32))
        mk(f"modesG{i}", np.zeros((NACT, 1), np.float32))
    shm["im"].set_part_layout_uniform(NG, 1)          # one packet per row of subapertures
    cfg = {}
    for i in "AB":
        cfg[i] = f"{tag}{i}.yaml"
        with open(cfg[i], "w") as f:
            f.write(config(lambda n: paths.get(n, f"{tag}{n}.im.shm"), i, sliced))
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.path.join(BUILD, "src") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    log = open(f"{tag}B.log", "w+")
    procs = [subprocess.Popen([EXE, "-c", cfg["A"], "-L"], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL),
             subprocess.Popen([EXE, "-c", cfg["B"], "-P", spin, "-d", "1", "-L"], env=env, stdout=log,
                              stderr=subprocess.STDOUT)]
    try:
        time.sleep(2)
        for p in procs:
            assert p.poll() is None, "daoCpuPipeline exited"
        im = shm["im"]
        for f in range(1, FRAMES + 1):
            c0 = {k: shm[k].get_counter() for k in ("modesGA", "modesGB")}
            img = spots(rng)
            for g in range(1, NG + 1):
                for row in range((g - 1) * BOX, g * BOX):
                    im.set_data_part(img[row], row * NX, g, NG, f)
                time.sleep(0.0005)
            im.image.md.contents.cnt2 = f
            im.set_data_part_finalize()
            t0 = time.time()
            while any(shm[k].get_counter() == c0[k] for k in c0):
                assert time.time() - t0 < 5, f"frame {f}: no output from both pipelines"
                time.sleep(0.001)
            for n in ("cal", "cent"):
                assert np.array_equal(shm[n + "A"].get_data(), shm[n + "B"].get_data()), f"frame {f}: {n}"
            for n in ("modes", "modesG"):
                np.testing.assert_allclose(shm[n + "B"].get_data(), shm[n + "A"].get_data(), rtol=1e-4, atol=1e-4,
                                           err_msg=f"frame {f}: {n}")
            assert shm["calB"].get_meta_data()["cnt2"] == f
        log.flush()
        log.seek(0)
        text = log.read()
        want = "the 2 first stage(s)" if sliced else "the 3 first stage(s)"
        assert want in text, f"daoCpuPipeline -P: no '{want}' in its log"
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(5)
        log.close()
        for f in list(paths.values()) + list(cfg.values()) + [f"{tag}B.log"]:
            try:
                os.remove(f)
            except FileNotFoundError:
                pass
