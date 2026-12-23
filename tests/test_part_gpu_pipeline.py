#!/usr/bin/env python3
"""
daoGpuPipeline -P (the trigger copied to the GPU packet by packet) against daoGpuPipeline
without -P.

The camera (this process) writes frames packet by packet into a host SHM with a packet
table. Two pipelines of the same stages read it, each with outputs of its own:
calIntensityNorm -> mvm -> applyGain -> mvm. Without -P the frame is copied to the GPU
once it is complete; with -P each packet is copied as soon as it is there. The stages are
the same: for every frame the outputs must agree, to the order of the GPU's sums (the
calibration's sum is made with atomic additions, in no fixed order).

    PYTHONPATH=$DAOROOT/python python -m pytest tests/test_part_gpu_pipeline.py

As a script, a latency bench (one pipeline at a time, each frame's packets spread over
--readout us; latency = the output's timestamp - the camera frame's, the time it was
complete):

    python3 tests/test_part_gpu_pipeline.py --bench [--readout 300] [--parts 30] [--spin -1]
"""
import argparse
import os
import subprocess
import sys
import time

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.path.dirname(HERE), "build")
EXE = os.path.join(BUILD, "apps", "daoGpuPipeline")
DAOROOT = os.environ.get("DAOROOT", os.path.expanduser("~/DAOROOT"))
sys.path.insert(0, os.path.join(DAOROOT, "python"))
import daoShm as d  # noqa: E402


def have_gpu():
    try:
        return subprocess.run(["nvidia-smi", "-L"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = [
    pytest.mark.skipif(not os.path.isfile(EXE), reason="daoGpuPipeline not built"),
    pytest.mark.skipif(not hasattr(d.shm, "set_part_layout"), reason="daoBase without the packet table"),
    pytest.mark.skipif(not have_gpu(), reason="no GPU"),
]

NX, NMODES, NACT = 560, 97, 96


class Bench:
    """The SHMs of a pyramid-like chain under tag, and the camera writing them."""

    def __init__(self, tag, parts, instances):
        self.tag, self.parts = tag, parts
        self.rng = np.random.default_rng(3)
        self.shm, self.paths = {}, {}
        y, x = np.mgrid[0:NX, 0:NX]
        mask = np.zeros((NX, NX), np.uint32)
        for cx, cy in ((140, 140), (420, 140), (140, 420), (420, 420)):   # 4 pupils
            mask[(x - cx) ** 2 + (y - cy) ** 2 < 54 ** 2] = 1
        self.nvalid = int(mask.sum())
        self.mk("im", np.zeros((NX, NX), np.uint16))
        self.mk("ff", (1 + 0.05 * self.rng.standard_normal((NX, NX))).astype(np.float32))
        self.mk("bg", np.full((NX, NX), 100, np.float32))
        self.mk("ref", (1e-5 * self.rng.standard_normal((NX, NX))).astype(np.float32))
        self.mk("pup", mask)
        self.mk("I2M", (0.1 * self.rng.standard_normal((NMODES, self.nvalid))).astype(np.float32))
        self.mk("gain", self.rng.uniform(0.5, 1.5, (NMODES, 1)).astype(np.float32))
        self.mk("M2A", (0.1 * self.rng.standard_normal((NACT, NMODES))).astype(np.float32))
        for i in instances:
            self.mk(f"cal{i}", np.zeros((self.nvalid, 1), np.float32))
            self.mk(f"modes{i}", np.zeros((NMODES, 1), np.float32))
            self.mk(f"modesG{i}", np.zeros((NMODES, 1), np.float32))
            self.mk(f"act{i}", np.zeros((NACT, 1), np.float32))
        self.shm["im"].set_part_layout_uniform(parts, 1)
        self.ranges = [self.shm["im"].get_part_range(p) for p in range(1, parts + 1)]
        self.frame = 0

    def mk(self, name, a):
        self.paths[name] = f"{self.tag}{name}.im.shm"
        self.shm[name] = d.shm(self.paths[name], a)

    def config(self, i):
        p = self.paths
        path = self.tag + i + ".yaml"
        with open(path, "w") as f:
            f.write(f"""device: 0
trigger: {{shm: {p['im']}}}
stages:
  - calIntensityNorm: {{in: {p['im']}, ff: {p['ff']}, bg: {p['bg']}, ref: {p['ref']}, validPix: {p['pup']},
                       illumPix: {p['pup']}, out: {p[f'cal{i}']}}}
  - mvm: {{in: {p[f'cal{i}']}, matrix: {p['I2M']}, out: {p[f'modes{i}']}}}
  - applyGain: {{in: {p[f'modes{i}']}, gain: {p['gain']}, out: {p[f'modesG{i}']}, modal: true}}
  - mvm: {{in: {p[f'modesG{i}']}, matrix: {p['M2A']}, out: {p[f'act{i}']}}}
""")
        return path

    def image(self):
        return np.clip(self.rng.normal(1000, 200, (NX, NX)), 0, 65535).astype(np.uint16)

    def write(self, img, readout_us=0.0, publish_after_us=0.0):
        """One frame, packet by packet, the packets spread over readout_us; its cnt2 set and
        the frame published (cnt0, timestamp) publish_after_us after the last packet."""
        im = self.shm["im"]
        self.frame += 1
        flat = img.ravel()
        step = readout_us * 1e-6 / self.parts
        t = time.perf_counter()
        for p, (pos, nb) in enumerate(self.ranges, 1):
            im.set_data_part(flat[pos:pos + nb], pos, p, self.parts, self.frame)
            if step > 0:
                t += step
                while time.perf_counter() < t:
                    pass
        t = time.perf_counter() + publish_after_us * 1e-6
        while time.perf_counter() < t:
            pass
        im.image.md.contents.cnt2 = self.frame
        im.set_data_part_finalize()


def atime_us(s):
    """The timestamp of s's last frame (CLOCK_REALTIME), us."""
    md = s.image.md[s.image.md[0].fifo_last_written]
    return md.atime.ts.tv_sec * 1e6 + md.atime.ts.tv_nsec * 1e-3


def start(cfg, extra, log):
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = os.path.join(BUILD, "src") + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    return subprocess.Popen([EXE, "-c", cfg, "-d", "1"] + extra + ["-L"], env=env, stdout=log,
                            stderr=subprocess.STDOUT)


def wait_ready(procs, logs, timeout=30):
    """Until each pipeline has captured its graph (CUDA start-up)."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        for p in procs:
            assert p.poll() is None, "daoGpuPipeline exited"
        texts = []
        for lg in logs:
            lg.flush()
            lg.seek(0)
            texts.append(lg.read())
        if all("triggered by" in t for t in texts):
            return
        time.sleep(0.2)
    raise AssertionError("daoGpuPipeline not started")


@pytest.mark.parametrize("spin", ["0", "-1"])
def test_gpu_pipeline_with_and_without_P(spin):
    tag = f"/tmp/tgp{os.getpid()}"
    b = Bench(tag, 30, "AB")
    logs = [open(f"{tag}{i}.log", "w+") for i in "AB"]
    procs = [start(b.config("A"), [], logs[0]), start(b.config("B"), ["-P", spin], logs[1])]
    try:
        wait_ready(procs, logs)
        for f in range(15):
            c0 = {k: b.shm[k].get_counter() for k in ("actA", "actB")}
            b.write(b.image(), 300, publish_after_us=200)
            t0 = time.time()
            while any(b.shm[k].get_counter() == c0[k] for k in c0):
                assert time.time() - t0 < 5, f"frame {f}: no output from both pipelines"
                time.sleep(0.0005)
            if f < 2:                                 # B starts by packets with the frame after the first
                continue
            for n in ("cal", "modes", "modesG", "act"):
                np.testing.assert_allclose(b.shm[n + "B"].get_data(), b.shm[n + "A"].get_data(), rtol=1e-4,
                                           atol=1e-6, err_msg=f"frame {f}: {n}")
            assert b.shm["calB"].image.md[0].cnt2 == b.frame, "cnt2 of the calibrated frame"
            # the stages ran on the published frame (its counters), not before its publication
            assert atime_us(b.shm["actB"]) >= atime_us(b.shm["im"]), f"frame {f}: output before the frame"
        logs[1].flush()
        logs[1].seek(0)
        text = logs[1].read()
        assert "packet by packet" in text, "daoGpuPipeline -P: never read the trigger by packets"
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(10)
        for lg in logs:
            lg.close()
        for path in list(b.paths.values()) + [f"{tag}{i}.yaml" for i in "AB"] + [f"{tag}{i}.log" for i in "AB"]:
            try:
                os.remove(path)
            except OSError:
                pass


def bench(args):
    tag = f"/tmp/bgp{os.getpid()}"
    b = Bench(tag, args.parts, "A")
    cfg = b.config("A")
    rows = []
    try:
        for name, extra in (("whole frames", []), ("whole, -W", ["-W"]), ("-P 0", ["-P", "0"]),
                            (f"-P {args.spin}", ["-P", str(args.spin)])):
            log = open(tag + ".log", "w+")
            p = start(cfg, extra + (["-C", str(args.cpu)] if args.cpu >= 0 else []), log)
            try:
                wait_ready([p], [log])
                lat = []
                out, im = b.shm["actA"], b.shm["im"]
                for f in range(args.frames):
                    c0 = out.get_counter()
                    b.write(b.image(), args.readout)
                    t0 = time.time()
                    while out.get_counter() == c0 and time.time() - t0 < 2:
                        pass
                    if f >= 20:
                        lat.append(atime_us(out) - atime_us(im))
                    time.sleep(args.period * 1e-6)
                lat = np.array(lat)
                rows.append((name, np.median(lat), np.percentile(lat, 90), lat.max()))
            finally:
                p.terminate()
                p.wait(10)
                log.close()
    finally:
        for path in list(b.paths.values()) + [cfg, tag + ".log"]:
            try:
                os.remove(path)
            except OSError:
                pass
    print(f"{NX}x{NX} uint16, {b.nvalid} valid pixels, {NMODES} modes, {NACT} actuators, {args.parts} packets over "
          f"{args.readout:g} us; latency after the frame is complete (us):")
    for name, med, p90, mx in rows:
        print(f"  {name:14s} median {med:7.1f}  p90 {p90:7.1f}  max {mx:7.1f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench", action="store_true", help="the latency bench (else run the test)")
    ap.add_argument("--parts", type=int, default=30)
    ap.add_argument("--readout", type=float, default=300.0, help="us over which a frame's packets are written")
    ap.add_argument("--spin", type=int, default=-1, help="-P spin_ns")
    ap.add_argument("--frames", type=int, default=500)
    ap.add_argument("--period", type=float, default=1000.0, help="us between two frames")
    ap.add_argument("--cpu", type=int, default=-1, help="-C for the pipeline")
    a = ap.parse_args()
    if a.bench:
        bench(a)
    else:
        sys.exit(pytest.main([__file__, "-v"]))
