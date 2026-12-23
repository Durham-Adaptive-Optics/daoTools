"""
Every program with -P (packet by packet), against itself without -P.

For each program, this process writes the input frames line by line into an SHM
with a packet table (daoShmSetData part + daoShmSetPartLayout), like a camera.
Two instances of the program read it: one without -P (whole frames, woken by the
frame's semaphore), one with -P (each packet as soon as it is there). For every
frame, their outputs must be equal: bit for bit where the computation is the same
element by element, to the rounding of a reordered sum otherwise (noted per case).
Each case runs with -P 0 (sleep while waiting) and -P -1 (spin).

Needs daoBase with the packet table (SHM layout 3) and a daoTools build:

    PYTHONPATH=$DAOROOT/python python -m pytest tests/test_part_apps.py
"""
import os
import subprocess
import sys
import time

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.path.dirname(HERE), "build")
APPS = os.path.join(BUILD, "apps")
DAOROOT = os.environ.get("DAOROOT", os.path.expanduser("~/DAOROOT"))
sys.path.insert(0, os.path.join(DAOROOT, "python"))
import daoShm as d  # noqa: E402

pytestmark = pytest.mark.skipif(not hasattr(d.shm, "set_part_layout"), reason="daoBase without the packet table")

FRAMES = 8
BOX, NG = 8, 8                      # Shack-Hartmann: NG x NG subapertures of BOX px
NX = BOX * NG
NSUBA = NG * NG


def spots(rng, dtype=np.float32):
    """A frame of NSUBA spots, each shifted at random by up to 2 px."""
    y, x = np.mgrid[0:NX, 0:NX]
    img = np.full((NX, NX), 100.0)
    for s in range(NSUBA):
        cx = (s % NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        cy = (s // NG) * BOX + BOX / 2 - 0.5 + rng.uniform(-2, 2)
        img += 2000 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * 1.2 ** 2))
    img += rng.normal(0, 5, img.shape)
    if np.issubdtype(dtype, np.integer):
        return np.clip(img, 0, 65535).astype(dtype)
    return img.astype(dtype)


def centres():
    c = (np.arange(NG) * BOX + BOX / 2 - 0.5).astype(np.float32)
    cx, cy = np.meshgrid(c, c)
    return np.concatenate([cx.ravel(), cy.ravel()])[:, None]


def template():
    """One spot of BOX x BOX per subaperture, stacked: the reference image of a correlation."""
    y, x = np.mgrid[0:BOX, 0:BOX]
    spot = 2000 * np.exp(-((x - BOX / 2 + 0.5) ** 2 + (y - BOX / 2 + 0.5) ** 2) / (2 * 1.2 ** 2))
    return np.tile(spot.astype(np.float32), (NSUBA, 1))


def windows(size, search):
    """One window per subaperture, around its centre (daoComputeCentroidWindows' table)."""
    c = centres()[:, 0]
    t = np.zeros((NSUBA, 9), np.float32)
    t[:, 0], t[:, 1] = c[:NSUBA], c[NSUBA:]
    t[:, 2] = t[:, 3] = size
    t[:, 4] = t[:, 5] = search
    return t


class Case:
    """One program: its statics, input, outputs and command line.

    statics: name -> array (shared by both instances); outputs: name -> array (one per
    instance, suffixed A / B); args(p, o): the arguments after the program name, p(name)
    the path of a static or of the input, o(name) of this instance's output; exact:
    the outputs compared bit for bit (else to rtol)."""

    def __init__(self, prog, frame, statics, outputs, args, rows=None, exact=True, rtol=1e-5, packet_rows=BOX,
                 wait=None, unpublished=()):
        self.prog, self.frame, self.statics, self.outputs, self.args = prog, frame, statics, outputs, args
        self.rows, self.exact, self.rtol, self.packet_rows, self.wait = rows, exact, rtol, packet_rows, wait
        self.unpublished = unpublished      # outputs written but not published (no cnt0): compared, not waited for


def cases():
    rng = np.random.default_rng(7)
    mask = (rng.uniform(size=(NX, NX)) > 0.4).astype(np.uint32)
    nmask = int(mask.sum())
    # OCAM2: the 16-bit sample (in a 120 x 1056-byte raw frame) of each of the 240 x 240 pixels
    ocam_lut = rng.permutation(120 * 1056 // 2)[:240 * 240].astype(np.int32).reshape(240, 240)
    illum = (mask * (rng.uniform(size=(NX, NX)) > 0.2)).astype(np.uint32)     # a part of the valid pixels
    # pyramid: the index of each pixel in the calibrated vector, -1 outside (scattered on purpose)
    valid = np.flatnonzero(rng.uniform(size=NX * NX) > 0.5)
    npws = valid.size
    pws_mask = np.full(NX * NX, -1, np.int32)
    pws_mask[valid] = rng.permutation(npws).astype(np.int32)
    pws_mask = pws_mask.reshape(NX, NX)
    # pyramid centroids: a disc of pupil pixels in the top-left quadrant (the other three
    # quadrants are +NX/2 to the right, +NX/2 down)
    h = NX // 2
    yy, xx = np.mgrid[0:h, 0:h]
    disc = ((xx - h / 2 + 0.5) ** 2 + (yy - h / 2 + 0.5) ** 2) < (h / 2 - 1) ** 2
    npup = int(disc.sum())
    pix_id = np.where(disc.ravel(), np.cumsum(disc.ravel()) - 1, -1).astype(np.int32).reshape(h, h)
    pix_map = (yy * NX + xx).astype(np.int32)
    return {
        "daoPixelExtract": Case(
            "daoPixelExtract", lambda r: spots(r, np.uint16),
            {"mask": mask},
            {"ext": np.zeros((nmask, 1), np.uint16)},
            lambda p, o: ["-S", p("in"), p("mask"), o("ext")]),
        "daoPixelSubstractExtract -N": Case(
            "daoPixelSubstractExtract", lambda r: spots(r),
            {"B": np.full((NX, NX), 90, np.float32), "mask": mask, "norm": np.full((1, 1), 1000, np.float32)},
            {"ext": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-N", "-S", p("in"), p("B"), p("mask"), o("ext"), p("norm")]),
        "daoPixelSubstractExtract uint16": Case(
            "daoPixelSubstractExtract", lambda r: spots(r, np.uint16),
            {"B": np.full((NX, NX), 90, np.uint16), "mask": mask, "norm": np.full((1, 1), 1, np.uint16)},
            {"ext": np.zeros((nmask, 1), np.uint16)},
            lambda p, o: ["-S", p("in"), p("B"), p("mask"), o("ext"), p("norm")]),
        "daoPixelCalibratePws": Case(
            "daoPixelCalibratePws", lambda r: spots(r, np.uint16),
            {"ff": (1 + 0.05 * rng.standard_normal((NX, NX))).astype(np.float32),
             "bg": np.full((NX, NX), 100, np.float32), "pmask": pws_mask},
            {"cal": np.zeros((npws, 1), np.float32), "flux": np.zeros((1, 1), np.float32)},
            lambda p, o: ["-S", p("in"), p("ff"), p("bg"), p("pmask"), o("cal"), o("flux")],
            unpublished=("flux",)),
        "daoComputeCentroid": Case(
            "daoComputeCentroid", lambda r: spots(r),
            {"ref": centres(), "thr": np.full((1, 1), 150, np.float32)},
            {"cent": np.zeros((3 * NSUBA, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("cent"), p("ref"), p("thr"), str(BOX), str(NSUBA)]),
        "daoComputeCentroidRelative": Case(
            "daoComputeCentroidRelative", lambda r: spots(r),
            {"ref": centres(), "thr": np.full((1, 1), 0.2, np.float32)},
            {"cent": np.zeros((4 * NSUBA, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("cent"), p("ref"), p("thr"), str(BOX), str(NSUBA)]),
        "daoComputeCentroidRelativeRef": Case(
            "daoComputeCentroidRelativeRef", lambda r: spots(r),
            {"ctr": centres(), "ref": (0.1 * rng.standard_normal((2 * NSUBA, 1))).astype(np.float32),
             "thr": np.full((1, 1), 0.2, np.float32)},
            {"cent": np.zeros((4 * NSUBA, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("cent"), p("ctr"), p("ref"), p("thr"), str(BOX), str(NSUBA)]),
        "daoComputeCentroidCorrelation": Case(
            "daoComputeCentroidCorrelation", lambda r: spots(r),
            {"ctr": centres(), "thr": np.full((1, 1), 150, np.float32)},
            {"cent": np.zeros((3 * NSUBA, 1), np.float32), "tpl": template()},
            lambda p, o: ["-S", p("in"), o("cent"), p("ctr"), o("tpl"), p("thr"), str(BOX), str(NSUBA), "1"],
            unpublished=("tpl",)),
        "daoComputeCentroidCorrelation -a": Case(
            "daoComputeCentroidCorrelation", lambda r: spots(r),
            {"ctr": centres(), "thr": np.full((1, 1), 150, np.float32)},
            {"cent": np.zeros((3 * NSUBA, 1), np.float32), "tpl": template()},
            lambda p, o: ["-a", "0.2", "-S", p("in"), o("cent"), p("ctr"), o("tpl"), p("thr"), str(BOX),
                          str(NSUBA), "1"]),
        "daoComputeCentroidCorrelationFFT": Case(
            "daoComputeCentroidCorrelationFFT", lambda r: spots(r),
            {"ctr": centres(), "thr": np.full((1, 1), 150, np.float32)},
            {"cent": np.zeros((3 * NSUBA, 1), np.float32), "tpl": template()},
            lambda p, o: ["-a", "0.2", "-S", p("in"), o("cent"), p("ctr"), o("tpl"), p("thr"), str(BOX),
                          str(NSUBA)]),
        "daoComputeCentroidCorrelationFFT double": Case(
            "daoComputeCentroidCorrelationFFT", lambda r: spots(r, np.float64),
            {"ctr": centres().astype(np.float64), "thr": np.full((1, 1), 150, np.float64)},
            {"cent": np.zeros((3 * NSUBA, 1), np.float64), "tpl": template().astype(np.float64)},
            lambda p, o: ["-S", p("in"), o("cent"), p("ctr"), o("tpl"), p("thr"), str(BOX), str(NSUBA)],
            unpublished=("tpl",)),
        "daoComputeCentroidWindows cog": Case(
            "daoComputeCentroidWindows", lambda r: spots(r),
            {"table": windows(BOX, 0), "thr": np.full((1, 1), 150, np.float32)},
            {"win": np.zeros((3 * NSUBA, 1), np.float32)},
            lambda p, o: ["-m", "cog", "-p", "barycenter", "-S", p("in"), o("win"), p("table"), "-", p("thr")]),
        "daoComputeCentroidWindows correlation": Case(
            "daoComputeCentroidWindows", lambda r: spots(r),
            {"table": windows(BOX - 2, 1), "tpl": template(), "thr": np.full((1, 1), 150, np.float32)},
            {"win": np.zeros((3 * NSUBA, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("win"), p("table"), p("tpl"), p("thr")]),
        "daoComputeCentroidPws": Case(
            "daoComputeCentroidPws", lambda r: spots(r),
            {"ref": (0.01 * rng.standard_normal((2 * npup, 1))).astype(np.float32), "thr": np.zeros((1, 1), np.float32),
             "pixId": pix_id, "pixIdMap": pix_map, "flux": np.full((1, 1), 5e5, np.float32)},
            {"slopes": np.zeros((2 * npup, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("slopes"), p("ref"), p("thr"), p("pixId"), p("pixIdMap"), p("flux"),
                          str(npup)]),
        "daoComputeIntensityPws": Case(
            "daoComputeIntensityPws", lambda r: spots(r),
            {"valid": mask, "validSub": illum},
            {"int": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-S", p("in"), o("int"), p("valid"), p("validSub")]),
        "daoCalIntensity": Case(
            "daoCalIntensity", lambda r: spots(r, np.uint16),
            {"ff": (1 + 0.05 * rng.standard_normal((NX, NX))).astype(np.float32),
             "bg": np.full((NX, NX), 100, np.float32), "iref": (1e-4 * rng.uniform(size=(NX, NX))).astype(np.float32),
             "valid": mask, "illum": illum},
            {"int": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-S", p("in"), p("ff"), p("bg"), p("iref"), p("valid"), p("illum"), o("int")]),
        "daoCalIntensityNorm": Case(
            "daoCalIntensityNorm", lambda r: spots(r, np.uint16),
            {"ff": (1 + 0.05 * rng.standard_normal((NX, NX))).astype(np.float32),
             "bg": np.full((NX, NX), 100, np.float32), "iref": rng.uniform(size=(NX, NX)).astype(np.float32),
             "valid": mask, "illum": illum},
            {"int": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-S", p("in"), p("ff"), p("bg"), p("iref"), p("valid"), p("illum"), o("int")]),
        "daoDescrambleOcam2": Case(
            "daoDescrambleOcam2", lambda r: r.integers(0, 256, (120, 1056), dtype=np.uint8),
            {"lut": ocam_lut},
            {"ocam": np.zeros((240, 240), np.uint16)},
            lambda p, o: ["-b", "1", "-S", p("in"), o("ocam"), p("lut")]),
        "daoDescrambleOcam2 -b 2": Case(
            "daoDescrambleOcam2", lambda r: r.integers(0, 256, (120, 1056), dtype=np.uint8),
            {"lut": ocam_lut},
            {"ocam": np.zeros((240, 240), np.uint16)},
            lambda p, o: ["-b", "2", "-S", p("in"), o("ocam"), p("lut")]),
        "daoPixelSubstractExtractNorm": Case(
            "daoPixelSubstractExtractNorm", lambda r: spots(r),
            {"B": np.full((NX, NX), 90, np.float32), "mask": mask},
            {"ext": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-S", p("in"), p("B"), p("mask"), o("ext")]),
        "daoPixelSubstractExtractNormImage": Case(
            "daoPixelSubstractExtractNormImage", lambda r: spots(r),
            {"B": np.full((NX, NX), 1e-4, np.float32), "mask": mask},
            {"ext": np.zeros((nmask, 1), np.float32)},
            lambda p, o: ["-S", p("in"), p("B"), p("mask"), o("ext")]),
    }


CASES = cases()


@pytest.fixture
def tag():
    t = f"/tmp/tpa{os.getpid()}"
    yield t
    for f in os.listdir("/tmp"):
        if f.startswith(os.path.basename(t)) and f.endswith(".im.shm"):
            try:
                os.remove(os.path.join("/tmp", f))
            except FileNotFoundError:
                pass


def run_case(case, tag, spin):
    rng = np.random.default_rng(11)
    shm, paths = {}, {}

    def mk(name, a):
        paths[name] = f"{tag}{name}.im.shm"
        shm[name] = d.shm(paths[name], a)

    first = case.frame(rng)
    mk("in", np.zeros_like(first))
    for n, a in case.statics.items():
        mk(n, a)
    for n, a in case.outputs.items():
        mk(n + "A", a.copy())
        mk(n + "B", a.copy())
    rows = first.shape[0]
    npkt = rows // case.packet_rows
    shm["in"].set_part_layout_uniform(npkt, 1)

    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.path.join(BUILD, "src") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    procs = []
    logB = open(f"{tag}B.log", "w+")                    # B says when it works packet by packet (-d 1)
    for inst, extra in (("A", []), ("B", ["-d", "1", "-P", spin])):
        args = case.args(lambda n: paths[n], lambda n, i=inst: paths[n + i])
        out = logB if inst == "B" else subprocess.DEVNULL
        procs.append(subprocess.Popen([os.path.join(APPS, case.prog)] + extra + args + ["-L"], env=env,
                                      stdout=out, stderr=subprocess.STDOUT))
    try:
        time.sleep(case.wait or 3.0)                    # their start-up pause
        for p in procs:
            assert p.poll() is None, f"{case.prog} exited"
        outs = list(case.outputs)
        for f in range(1, FRAMES + 1):
            img = first if f == 1 else case.frame(rng)
            c0 = {n + i: shm[n + i].get_counter() for n in outs if n not in case.unpublished for i in "AB"}
            flat = img.reshape(rows, -1)
            for k in range(npkt):
                for row in range(k * case.packet_rows, (k + 1) * case.packet_rows):
                    shm["in"].set_data_part(flat[row], row * flat.shape[1], k + 1, npkt, f)
                time.sleep(0.0003)
            shm["in"].image.md.contents.cnt2 = f
            shm["in"].set_data_part_finalize()
            t0 = time.time()
            while any(shm[k].get_counter() == c0[k] for k in c0):
                assert time.time() - t0 < 5, f"{case.prog} frame {f}: no output from both"
                time.sleep(0.001)
            for n in outs:
                a, b = shm[n + "A"].get_data(), shm[n + "B"].get_data()
                if case.exact:
                    assert np.array_equal(a, b), f"{case.prog} frame {f}: {n} differs"
                else:
                    np.testing.assert_allclose(b, a, rtol=case.rtol, atol=case.rtol,
                                               err_msg=f"{case.prog} frame {f}: {n}")
            assert shm[outs[0] + "B"].get_meta_data()["cnt2"] == f
        logB.flush()
        logB.seek(0)
        assert "packet by packet" in logB.read(), f"{case.prog} -P did not work packet by packet"
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(5)
        logB.close()
        os.remove(f"{tag}B.log")


@pytest.mark.parametrize("spin", ["0", "-1"])
@pytest.mark.parametrize("name", list(CASES))
def test_with_and_without_P(name, spin, tag):
    case = CASES[name]
    if not os.path.isfile(os.path.join(APPS, case.prog)):
        pytest.skip(f"{case.prog} not built")
    run_case(case, tag, spin)
