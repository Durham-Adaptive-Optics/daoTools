#!/usr/bin/env python3
"""
daoGpuPipeline combine: the DM channels summed on the host after the GPU stages.

A pipeline slice (GPU, host SHMs) -> combine (nb: 3): the slice writes dmCmd00, the
test writes dmCmd01 and dmCmd02 (other processes in a real loop). Each frame dmCmd must
be dmCmd00 + dmCmd01 + dmCmd02 (daoShmCombine's sum, in channel order: bit for bit),
with dmCmd00's cnt2, including after the other channels change. A stage before it writes
another output, which must be complete with the same cnt2. Then again with first: true, and
with clip: dmCmd limited, the sum itself in another SHM.

    python3 tests/test_gpu_pipeline_combine.py        (after waf build; exit code = failures)
"""
import os
import signal
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(os.path.dirname(HERE), "build")
DAOROOT = os.environ.get("DAOROOT", os.path.expanduser("~/DAOROOT"))
sys.path.insert(0, os.path.join(DAOROOT, "python"))
import daoShm  # noqa: E402

D = "/dev/shm/daoGpuCombineTest"
N = 97


def main(first, clip=None):
    os.makedirs(D, exist_ok=True)
    P = lambda n: f"{D}/{n}.im.shm"
    rng = np.random.default_rng(0)
    src = daoShm.shm(P("gcIn"), np.zeros((2 * N, 1), np.float32))
    ch = [daoShm.shm(P(f"gcDmCmd{k:02d}"), (0.1 * rng.standard_normal((N, 1))).astype(np.float32))
          for k in range(3)]
    out = daoShm.shm(P("gcDmCmd"), np.zeros((N, 1), np.float32))
    total = daoShm.shm(P("gcSum"), np.zeros((N, 1), np.float32))
    mid = daoShm.shm(P("gcMid"), np.zeros((2 * N - 5, 1), np.float32))
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write(f"""device: 0
trigger: {{shm: {P('gcIn')}}}
stages:
  - slice: {{in: {P('gcIn')}, out: {P('gcMid')}, offset: 5}}
  - slice: {{in: {P('gcMid')}, out: {P('gcDmCmd00')}, offset: 5}}
  - combine: {{out: {P('gcDmCmd')}, nb: 3, first: {str(first).lower()}{f", clip: {clip}, sum: " + P("gcSum") if clip else ""}}}
""")
        cfg = f.name
    env = dict(os.environ, LD_LIBRARY_PATH=os.path.join(BUILD, "src") + ":" + os.environ.get("LD_LIBRARY_PATH", ""))
    p = subprocess.Popen([os.path.join(BUILD, "apps", "daoGpuPipeline"), "-c", cfg, "-d", "1", "-L"], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(4)                                     # CUDA start-up, the graph
    failures = 0
    for step in range(3):
        before = failures
        if step:                                      # other processes write the other channels
            for c in ch[1:]:
                c.set_data((0.1 * rng.standard_normal((N, 1))).astype(np.float32))
        for i in range(20):
            x = rng.standard_normal((2 * N, 1)).astype(np.float32)
            src.image.md[0].cnt2 = 100 * step + i
            c0 = out.get_counter()
            src.set_data(x)
            t0 = time.time()
            while out.get_counter() == c0 and time.time() - t0 < 2:
                time.sleep(0.0005)
            if out.get_counter() == c0:
                print(f"step {step} frame {i}: TIMEOUT")
                failures += 1
                continue
            expect = (x[10:10 + N] + ch[1].get_data()) + ch[2].get_data()
            got = out.get_data()
            if clip:
                if not np.array_equal(total.get_data(), expect) or total.image.md[0].cnt2 != 100 * step + i:
                    print(f"step {step} frame {i}: wrong sum, cnt2 {total.image.md[0].cnt2}")
                    failures += 1
                expect = np.clip(expect, -clip, clip)
            if not np.array_equal(got, expect):
                print(f"step {step} frame {i}: max error {np.abs(got - expect).max():.3g}")
                failures += 1
            if out.image.md[0].cnt2 != 100 * step + i:
                print(f"step {step} frame {i}: cnt2 {out.image.md[0].cnt2}, expected {100 * step + i}")
                failures += 1
            while ch[0].image.md[0].cnt2 != 100 * step + i and time.time() - t0 < 2:
                time.sleep(0.0005)                    # the last output published
            if mid.image.md[0].cnt2 != 100 * step + i or not np.array_equal(mid.get_data(), x[5:]):
                print(f"step {step} frame {i}: wrong intermediate output, cnt2 {mid.image.md[0].cnt2}")
                failures += 1
        print(f"first: {first}, clip: {clip}, step {step} (other channels {'changed' if step else 'initial'}): "
              f"{'PASS' if failures == before else 'FAIL'}")
    p.send_signal(signal.SIGINT)
    try:
        log, _ = p.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        log, _ = p.communicate()
    if failures:
        print(log)
    os.remove(cfg)
    names = set()
    for n in os.listdir(D):
        names.add(n.split(".")[0])
        os.remove(os.path.join(D, n))
    os.rmdir(D)
    for sem in os.listdir("/dev/shm"):
        if sem.startswith("sem.") and sem[4:].rsplit("_", 1)[0] in names:
            os.remove(os.path.join("/dev/shm", sem))
    print("ALL PASSED" if not failures else f"FAILED: {failures}")
    return failures


if __name__ == "__main__":
    sys.exit(main(False) + main(True) + main(True, clip=0.5))
