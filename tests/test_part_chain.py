"""
A Shack-Hartmann chain computed while the camera reads out (-P), against the same
chain by whole frames.

The camera (this process) writes uint16 frames of spots line by line into an SHM
with a packet table, one packet per row of subapertures. Two chains read it:

  A (whole frames): daoPixelCalibrate -> daoComputeCentroid -> daoMvM
  B (-P, by parts): daoPixelCalibrate -P -> daoComputeCentroid -P -> daoMvM -P

B's stages pass the packets on (the calibrated image keeps the camera's packets,
the centroids are announced by groups of subapertures, the MVM accumulates the
slopes as they come). For every frame, B's calibrated image and centroids must be
bit for bit A's, and its MVM output equal to A's but for the order of the sums.

Needs daoBase with the packet table (SHM layout 3) and a daoTools build:

    PYTHONPATH=$DAOROOT/python python -m pytest tests/test_part_chain.py
"""
import os
import subprocess
import sys
import time

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.path.dirname(HERE), "build")
DAOROOT = os.environ.get("DAOROOT", os.path.expanduser("~/DAOROOT"))
sys.path.insert(0, os.path.join(DAOROOT, "python"))
import daoShm as d  # noqa: E402

APPS = os.path.join(BUILD, "apps")
BOX, NG = 8, 10
NX, NSUBA, NACT = BOX * NG, NG * NG, 32
FRAMES = 15

pytestmark = [
    pytest.mark.skipif(not os.path.isfile(os.path.join(APPS, "daoMvM")), reason="daoTools not built"),
    pytest.mark.skipif(not hasattr(d.shm, "set_part_layout"), reason="daoBase without the packet table"),
]


def spots(rng):
    """A frame of NSUBA spots, each shifted at random by up to 2 px."""
    y, x = np.mgrid[0:NX, 0:NX]
    img = np.full((NX, NX), 100.0)
    for s in range(NSUBA):
        cx = (s % NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        cy = (s // NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        img += 2000 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * 1.2 ** 2))
    return np.clip(img + rng.normal(0, 5, img.shape), 0, 65535).astype(np.uint16)


@pytest.fixture
def chains():
    tag = f"/tmp/tpk{os.getpid()}"
    rng = np.random.default_rng(3)
    c = (np.arange(NG) * BOX + BOX / 2 - 0.5).astype(np.float32)
    cx, cy = np.meshgrid(c, c)
    shm, paths = {}, {}

    def mk(name, a):
        paths[name] = f"{tag}{name}.im.shm"
        shm[name] = d.shm(paths[name], a)

    mk("raw", np.zeros((NX, NX), np.uint16))
    mk("ff", (1 + 0.05 * rng.standard_normal((NX, NX))).astype(np.float32))
    mk("bg", np.full((NX, NX), 100, np.float32))
    mk("ref", np.concatenate([cx.ravel(), cy.ravel()])[:, None])
    mk("thr", np.full((1, 1), 50, np.float32))
    mk("M", (0.1 * rng.standard_normal((NACT, 2 * NSUBA))).astype(np.float32))
    for chain in "AB":
        mk(f"cal{chain}", np.zeros((NX, NX), np.float32))
        mk(f"cent{chain}", np.zeros((3 * NSUBA, 1), np.float32))
        mk(f"modes{chain}", np.zeros((NACT, 1), np.float32))
    shm["raw"].set_part_layout_uniform(NG, 1)          # one packet per row of subapertures, ids 1..NG
    yield shm, paths, rng
    for p in paths.values():
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def start(paths, chain, part):
    p = lambda n: paths[n]  # noqa: E731
    P = ["-P", "0"] if part else []
    cmds = [
        ["daoPixelCalibrate"] + P + ["-S", p("raw"), p("ff"), p("bg"), p(f"cal{chain}"), "-L"],
        ["daoComputeCentroid"] + P + ["-S", p(f"cal{chain}"), p(f"cent{chain}"), p("ref"), p("thr"), str(BOX),
                                      str(NSUBA), "-L"],
        ["daoMvM"] + P + ["-N", "1", "-S", p(f"cent{chain}"), p("M"), p(f"modes{chain}"), "-L"],
    ]
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.path.join(BUILD, "src") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    return [subprocess.Popen([os.path.join(APPS, c[0])] + c[1:], env=env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL) for c in cmds]


def test_chain_by_parts_matches_whole_frames(chains):
    shm, paths, rng = chains
    procs = start(paths, "A", False)
    procs += start(paths, "B", True)
    try:
        t0 = time.time()
        while d.shm_info(paths["centB"])["part_count"] == 0:
            assert time.time() - t0 < 15, "the -P chain did not start"
            time.sleep(0.05)
        time.sleep(3)                                  # daoMvM -P and the whole-frame stages up
        raw = shm["raw"]
        for f in range(1, FRAMES + 1):
            c0 = {k: shm[k].get_counter() for k in ("modesA", "modesB")}
            img = spots(rng)
            for g in range(1, NG + 1):                 # line by line, a row of subapertures per packet
                for row in range((g - 1) * BOX, g * BOX):
                    raw.set_data_part(img[row], row * NX, g, NG, f)
                time.sleep(0.0005)
            raw.image.md.contents.cnt2 = f
            raw.set_data_part_finalize()
            t0 = time.time()
            while any(shm[k].get_counter() == c0[k] for k in c0):
                assert time.time() - t0 < 5, f"frame {f}: no output from both chains"
                time.sleep(0.001)
            assert np.array_equal(shm["calA"].get_data(), shm["calB"].get_data()), f"frame {f}: calibration"
            assert np.array_equal(shm["centA"].get_data(), shm["centB"].get_data()), f"frame {f}: centroids"
            np.testing.assert_allclose(shm["modesB"].get_data(), shm["modesA"].get_data(), rtol=1e-4, atol=1e-4,
                                       err_msg=f"frame {f}: MVM")
            assert shm["modesB"].get_meta_data()["cnt2"] == f
    finally:
        for pr in procs:
            pr.terminate()
        for pr in procs:
            pr.wait(5)
