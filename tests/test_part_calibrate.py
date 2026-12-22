"""
daoPixelCalibrate -P: calibration packet by packet while the frame is written.

A camera process writes uint16 frames line by line into an SHM with a packet
table (daoShmSetPartLayoutUniform, ids from 1); daoPixelCalibrate -P calibrates
each packet as soon as it is complete, announces it on its output, publishes the
frame at its end. The test reads every calibrated packet as soon as it is
announced (wait_part_range) and checks its values, in the three wait modes
(sleep, spin, spin then sleep), and that without -P the same program still
calibrates whole frames.

Needs daoBase with the packet table (SHM layout 3) and a daoTools build:

    PYTHONPATH=$DAOROOT/python python -m pytest tests/test_part_calibrate.py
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

EXE = os.path.join(BUILD, "apps", "daoPixelCalibrate")
ROWS, COLS, LINES, FRAMES = 240, 240, 8, 20
NPKT = ROWS // LINES

pytestmark = [
    pytest.mark.skipif(not os.path.isfile(EXE), reason="daoTools not built"),
    pytest.mark.skipif(not hasattr(d.shm, "set_part_layout"), reason="daoBase without the packet table"),
]

WRITER = """
import time, numpy as np, daoShm as d
w = d.shm('{raw}')
for f in range(1, {frames} + 1):
    for p in range(1, {npkt} + 1):
        for l in range({lines}):
            row = (p - 1) * {lines} + l
            w.set_data_part(np.full({cols}, (f * 7 + row) % 60000, np.uint16), row * {cols}, p, {npkt}, f)
        time.sleep(0.0005)
    w.set_data_part_finalize()
    time.sleep(0.005)
"""


def expected(f, rows):
    """(raw - bg) * ff of frame f, rows rows, with bg = 1, ff = 2."""
    return (((f * 7 + rows) % 60000).astype(np.float32) - 1) * 2


@pytest.fixture
def shms():
    tag = f"/tmp/tpc{os.getpid()}"
    paths = {n: f"{tag}{n}.im.shm" for n in ("raw", "ff", "bg", "cal")}
    s = {
        "raw": d.shm(paths["raw"], np.zeros((ROWS, COLS), np.uint16)),
        "ff": d.shm(paths["ff"], np.full((ROWS, COLS), 2, np.float32)),
        "bg": d.shm(paths["bg"], np.full((ROWS, COLS), 1, np.float32)),
        "cal": d.shm(paths["cal"], np.zeros((ROWS, COLS), np.float32)),
    }
    s["raw"].set_part_layout_uniform(NPKT, 1)
    yield s, paths
    for p in paths.values():
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def start(paths, extra):
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.path.join(BUILD, "src") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    return subprocess.Popen([EXE] + extra + ["-S", paths["raw"], paths["ff"], paths["bg"], paths["cal"], "-L"],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def writer(paths):
    code = WRITER.format(raw=paths["raw"], frames=FRAMES, npkt=NPKT, lines=LINES, cols=COLS)
    return subprocess.Popen([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=os.path.join(DAOROOT, "python")))


@pytest.mark.parametrize("spin", ["0", "-1", "50000"])
def test_packet_by_packet(shms, spin):
    s, paths = shms
    pc = start(paths, ["-P", spin])
    try:
        t0 = time.time()
        while d.shm_info(paths["cal"])["part_count"] == 0:      # the output gets the input's table
            assert time.time() - t0 < 10, "daoPixelCalibrate -P did not start"
            time.sleep(0.05)
        w = writer(paths)
        bad = []
        cal = s["cal"]
        for f in range(1, FRAMES + 1):
            for p in range(1, NPKT + 1):
                res, view, pos, nb = cal.wait_part_range(f, p, timeout=5)
                assert res == cal.DAO_SUCCESS, f"frame {f} packet {p}: {res}"
                assert (pos, nb) == ((p - 1) * LINES * COLS, LINES * COLS)
                rows = np.arange((p - 1) * LINES, p * LINES)
                if not np.all(view.reshape(ROWS, COLS)[rows, :] == expected(f, rows)[:, None]):
                    bad.append((f, p))
        assert w.wait(30) == 0
        assert bad == []
        time.sleep(0.1)
        assert cal.get_meta_data()["cnt2"] == FRAMES                 # frame ID: the input's frame number
    finally:
        pc.terminate()
        pc.wait(5)


def test_without_P_whole_frames(shms):
    s, paths = shms
    pc = start(paths, [])
    try:
        time.sleep(3)                                                # its 2 s start-up pause
        c0 = s["cal"].get_counter()
        frame = ((7 + np.arange(ROWS)) % 60000).astype(np.uint16)[:, None].repeat(COLS, axis=1)
        s["raw"].set_data(frame)
        t0 = time.time()
        while s["cal"].get_counter() == c0:
            assert time.time() - t0 < 5, "no calibrated frame"
            time.sleep(0.01)
        assert np.all(s["cal"].get_data() == expected(1, np.arange(ROWS))[:, None])
    finally:
        pc.terminate()
        pc.wait(5)
