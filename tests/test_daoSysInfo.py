"""libdaoSysInfo through its ctypes binding (src/python/daoSysInfo.py).

The library is taken from the build (build/src) or $DAOROOT/lib; skipped when not built.
What is checked against the system itself:
  - the cores: as many as the system has, loads between 0 and 100, isolated as in /sys;
  - a busy thread pinned on a quiet core shows on that core, with a load near 100 %
    (SCHED_OTHER, one second: it disturbs nobody);
  - a real-time thread (SCHED_FIFO, sleeping) shows with its policy, priority and affinity
    (skipped when real-time scheduling is not allowed);
  - the kernel threads are left out unless asked for;
  - the GPUs: names and memory when NVML works, a reason otherwise;
  - the getters count past max.
"""
import os
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src", "python"))

BUILT = os.path.join(ROOT, "build", "src", "libdaoSysInfo.so")
if os.path.exists(BUILT):
    os.environ.setdefault("DAO_SYSINFO_LIB", BUILT)

import daoSysInfo  # noqa: E402

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only"),
    pytest.mark.skipif(daoSysInfo.available() != "", reason="libdaoSysInfo not built"),
]


def reading(seconds=0.5):
    """A SysInfo with two updates `seconds` apart: loads over that time."""
    s = daoSysInfo.SysInfo()
    s.update()
    time.sleep(seconds)
    s.update()
    return s


def quiet_core():
    """The least loaded core this process may run on (not isolated): for the busy test."""
    s = reading()
    mine = os.sched_getaffinity(0)
    cores = [c for c in s.cores() if c["online"] and c["id"] in mine and not c["isolated"]]
    return min(cores, key=lambda c: c["load"])["id"]


def test_cores():
    s = reading()
    cores = s.cores()
    assert len(cores) == os.sysconf("SC_NPROCESSORS_CONF")
    assert [c["id"] for c in cores] == list(range(len(cores)))
    isolated = open("/sys/devices/system/cpu/isolated").read().strip()
    for c in cores:
        if c["online"]:
            assert 0 <= c["load"] <= 100.5
            assert c["load"] == pytest.approx(c["user"] + c["system"] + c["irq"] + _steal(c), abs=0.5)
        if not isolated:
            assert c["isolated"] == 0


def _steal(c):
    """load = user + system + irq + steal: steal is what is left (0 outside VMs)."""
    return max(0.0, c["load"] - c["user"] - c["system"] - c["irq"])


def test_busy_thread_on_its_core():
    core = quiet_core()
    busy = subprocess.Popen([sys.executable, "-c",
                             "import os, time\n"
                             "os.sched_setaffinity(0, {%d})\n"
                             "end = time.time() + 3\n"
                             "while time.time() < end: pass\n" % core])
    try:
        time.sleep(0.5)  # pinned and spinning
        s = reading(1.0)
        mine = [t for t in s.threads("pinned") if t["pid"] == busy.pid]
        assert mine, "the pinned thread is not listed"
        t = mine[0]
        assert t["cpu"] == core
        assert t["affinity"] == str(core) and t["ncpus"] == 1
        assert t["policyName"] == "OTHER" and t["priority"] == 0
        assert t["load"] > 80
        assert t["process"].startswith("python")
        assert s.cores()[core]["load"] > 80
    finally:
        busy.kill()
        busy.wait()


def test_realtime_thread():
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(1))
        os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    except PermissionError:
        pytest.skip("real-time scheduling not allowed here (ulimit -r)")
    rt = subprocess.Popen([sys.executable, "-c",
                           "import os, time\n"
                           "os.sched_setaffinity(0, {0})\n"
                           "os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(7))\n"
                           "time.sleep(5)\n"])  # sleeps: takes no CPU
    try:
        time.sleep(0.5)
        s = reading(0.2)
        mine = [t for t in s.threads("rt") if t["pid"] == rt.pid]
        assert mine, "the SCHED_FIFO thread is not listed"
        t = mine[0]
        assert t["policyName"] == "FIFO" and t["priority"] == 7
        assert t["affinity"] == "0"
        assert t["load"] < 5
        assert t["nvcsw"] >= 0 and t["nivcsw"] >= 0
        # not real-time: not among the rt ones
        assert all(x["policy"] in (1, 2) for x in s.threads("rt"))
    finally:
        rt.kill()
        rt.wait()


def test_kernel_threads_left_out():
    s = reading(0.1)
    assert not any(t["kernel"] for t in s.threads("all"))
    with_kernel = s.threads("all", kernel=True)
    assert any(t["kernel"] and t["pid"] == 2 for t in with_kernel)  # kthreadd
    assert len(with_kernel) > len(s.threads("all"))


def test_gpus():
    s = reading(0.1)
    gpus = s.gpus()
    if not gpus:
        assert s.gpu_status  # says why
        return
    assert s.gpu_status == ""
    for i, g in enumerate(gpus):
        assert g["index"] == i
        assert g["name"]
        assert g["memTotal"] > 0 and 0 <= g["memUsed"] <= g["memTotal"]
        assert -1 <= g["util"] <= 100


def test_getters_count_past_max():
    s = reading(0.1)
    lib = daoSysInfo._lib
    n = lib.daoSysInfoCores(s._h, (daoSysInfo._Core * 1)(), 1)
    assert n == len(s.cores()) and n >= 1
    total = lib.daoSysInfoThreads(s._h, (daoSysInfo._Thread * 1)(), 1, 3)
    assert total == len(s.threads("all"))


def test_struct_sizes_match_the_header(tmp_path):
    """ctypes' structures (and the Rust ones, checked by cargo test in daoShmCore: 36, 200,
    120) have the sizes of daoSysInfo.h's, compiled here."""
    import ctypes
    import shutil
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler")
    src = tmp_path / "sizes.c"
    src.write_text('#include <stdio.h>\n#include "daoSysInfo.h"\nint main(void)\n{\n'
                   '    printf("%zu %zu %zu", sizeof(daoSysCore), sizeof(daoSysThread), sizeof(daoSysGpu));\n'
                   '    return 0;\n}\n')
    exe = tmp_path / "sizes"
    subprocess.run([cc, "-I", os.path.join(ROOT, "include"), str(src), "-o", str(exe)], check=True)
    sizes = [int(x) for x in subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.split()]
    assert sizes == [ctypes.sizeof(daoSysInfo._Core), ctypes.sizeof(daoSysInfo._Thread), ctypes.sizeof(daoSysInfo._Gpu)]
    assert sizes == [36, 200, 120]


def test_save(tmp_path):
    """save() writes the last reading as JSON: every thread (the kernel's too) with its note,
    the cores and the GPUs; one per line; the default name is in $DAODATA."""
    import json
    s = reading(0.2)
    path = daoSysInfo.save(s, str(tmp_path / "snap.json"), shown="pinned")
    d = json.load(open(path))
    assert d["shown"] == "pinned" and d["host"] and d["time"]
    assert len(d["cores"]) == len(s.cores())
    assert any(t["kernel"] for t in d["threads"])
    assert all("note" in t and "level" in t for t in d["threads"])
    assert len(d["gpus"]) == len(s.gpus())
    lines = open(path).read().splitlines()
    assert len(lines) > len(d["threads"])  # one thread per line
    os.environ["DAODATA"] = str(tmp_path)
    try:
        assert daoSysInfo.default_path().startswith(str(tmp_path) + "/daoSysInfo_")
    finally:
        del os.environ["DAODATA"]
