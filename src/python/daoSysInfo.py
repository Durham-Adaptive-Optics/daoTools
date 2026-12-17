"""daoSysInfo -- the cores, the real-time threads and the NVIDIA GPUs, read on demand.

The Python side of libdaoSysInfo (daoSysInfo.h), through ctypes: nothing to compile.

    from daoSysInfo import SysInfo
    s = SysInfo()
    s.update()              # a reading; the loads are since the previous one
    s.cores()               # [{'id', 'online', 'isolated', 'nohz', 'load', 'user', ...}, ...]
    s.threads()             # the real-time or pinned threads ('all', 'rt'; kernel=True)
    s.gpus()                # [{'index', 'name', 'util', 'memUsed', 'temperature', ...}, ...]
    s.gpu_status            # why there is no GPU ('' when NVML works)
    save(s)                 # the last reading as JSON: $DAODATA/daoSysInfo_<host>_<time>.json

    python daoSysInfo.py           # a reading over one second, as a table
    python daoSysInfo.py --save [FILE]   # ... saved as JSON (default name above)

The library is looked for in $DAO_SYSINFO_LIB, the loader's path (LD_LIBRARY_PATH),
$DAOROOT/lib and $DAOROOT/lib64. Linux only.
"""

import ctypes
import json
import os
import socket
import time

__all__ = ["SysInfo", "available", "findings", "snapshot", "save", "POLICIES", "THROTTLE_REASONS"]


class _Core(ctypes.Structure):
    _fields_ = [("id", ctypes.c_int32), ("online", ctypes.c_int32), ("isolated", ctypes.c_int32),
                ("nohz", ctypes.c_int32), ("load", ctypes.c_float), ("user", ctypes.c_float),
                ("system", ctypes.c_float), ("irq", ctypes.c_float), ("iowait", ctypes.c_float)]


class _Thread(ctypes.Structure):
    _fields_ = [("pid", ctypes.c_int32), ("tid", ctypes.c_int32), ("process", ctypes.c_char * 32),
                ("name", ctypes.c_char * 32), ("cpu", ctypes.c_int32), ("policy", ctypes.c_int32),
                ("priority", ctypes.c_int32), ("nice", ctypes.c_int32), ("load", ctypes.c_float),
                ("nivcswRate", ctypes.c_float), ("nvcsw", ctypes.c_uint64), ("nivcsw", ctypes.c_uint64),
                ("migrations", ctypes.c_int64), ("ncpus", ctypes.c_int32), ("isolated", ctypes.c_int32),
                ("affinity", ctypes.c_char * 64), ("kernel", ctypes.c_int32)]


class _Gpu(ctypes.Structure):
    _fields_ = [("index", ctypes.c_int32), ("name", ctypes.c_char * 64), ("util", ctypes.c_float),
                ("memUtil", ctypes.c_float), ("memUsed", ctypes.c_uint64), ("memTotal", ctypes.c_uint64),
                ("temperature", ctypes.c_int32), ("smClock", ctypes.c_int32), ("memClock", ctypes.c_int32),
                ("power", ctypes.c_int32), ("throttle", ctypes.c_uint64)]


_WHICH = {"rt": 1, "pinned": 2, "all": 3}

#: sched policy numbers (sched.h)
POLICIES = {0: "OTHER", 1: "FIFO", 2: "RR", 3: "BATCH", 5: "IDLE", 6: "DEADLINE"}

#: NVML clock event (throttle) reasons
THROTTLE_REASONS = {
    0x1: "idle", 0x2: "application clocks", 0x4: "power cap", 0x8: "hardware slowdown",
    0x10: "sync boost", 0x20: "software thermal", 0x40: "hardware thermal",
    0x80: "power brake", 0x100: "display clocks",
}


def _load():
    names = []
    if os.environ.get("DAO_SYSINFO_LIB"):
        names.append(os.environ["DAO_SYSINFO_LIB"])
    names.append("libdaoSysInfo.so")
    root = os.environ.get("DAOROOT")
    if root:
        names += [os.path.join(root, "lib", "libdaoSysInfo.so"), os.path.join(root, "lib64", "libdaoSysInfo.so")]
    errors = []
    for n in names:
        try:
            lib = ctypes.CDLL(n)
        except OSError as e:
            errors.append(str(e))
            continue
        lib.daoSysInfoOpen.restype = ctypes.c_void_p
        lib.daoSysInfoClose.argtypes = [ctypes.c_void_p]
        lib.daoSysInfoUpdate.argtypes = [ctypes.c_void_p]
        lib.daoSysInfoCores.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Core), ctypes.c_int]
        lib.daoSysInfoThreads.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Thread), ctypes.c_int, ctypes.c_int]
        lib.daoSysInfoGpus.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Gpu), ctypes.c_int]
        lib.daoSysInfoGpuStatus.argtypes = [ctypes.c_void_p]
        lib.daoSysInfoGpuStatus.restype = ctypes.c_char_p
        return lib, ""
    return None, "libdaoSysInfo.so not found (" + "; ".join(errors[-2:]) + ")"


_lib, _why = None, None


def available():
    """'' when the library can be used, otherwise why not."""
    global _lib, _why
    if _why is None:
        _lib, _why = _load()
    return _why


def _dict(c):
    d = {}
    for name, _ in c._fields_:
        v = getattr(c, name)
        d[name] = v.decode(errors="replace") if isinstance(v, bytes) else v
    return d


class SysInfo:
    """A handle on libdaoSysInfo; update() reads, the others return the last reading."""

    def __init__(self):
        why = available()
        if why:
            raise OSError(why)
        self._h = _lib.daoSysInfoOpen()
        if not self._h:
            raise OSError("daoSysInfoOpen failed")

    def close(self):
        if self._h:
            _lib.daoSysInfoClose(self._h)
            self._h = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def update(self):
        """Reads the cores, the threads and the GPUs; the loads are since the previous call."""
        if _lib.daoSysInfoUpdate(self._h) != 0:
            raise OSError("daoSysInfoUpdate: /proc cannot be read")

    @staticmethod
    def _get(fn, struct, h, *extra):
        n = 64
        while True:
            buf = (struct * n)()
            total = fn(h, buf, n, *extra)
            if total <= n:
                return [_dict(buf[i]) for i in range(total)]
            n = total + 16

    def cores(self):
        return self._get(_lib.daoSysInfoCores, _Core, self._h)

    def threads(self, which="pinned", kernel=False):
        """'rt': SCHED_FIFO / SCHED_RR; 'pinned': those and the ones allowed on half the
        cores or fewer; 'all'. kernel: the kernel's threads too. Each with 'policyName'."""
        out = self._get(_lib.daoSysInfoThreads, _Thread, self._h, _WHICH[which] | (0x100 if kernel else 0))
        for t in out:
            t["policyName"] = POLICIES.get(t["policy"], str(t["policy"]))
        return out

    def gpus(self):
        """Each with 'throttleReasons', the names of the throttle bits."""
        out = self._get(_lib.daoSysInfoGpus, _Gpu, self._h)
        for g in out:
            g["throttleReasons"] = [n for bit, n in THROTTLE_REASONS.items() if g["throttle"] & bit]
        return out

    @property
    def gpu_status(self):
        return _lib.daoSysInfoGpuStatus(self._h).decode(errors="replace")


# A real-time thread preempted more often than this (involuntary switches a second) is shown.
PREEMPT_RATE = 1.0
# Another thread using more than this (% of a core) on a real-time thread's core is shown.
SHARE_LOAD = 5.0


def findings(threads, ncores):
    """What to look at, per thread: {tid: (level, text)}, level 'error' or 'warning'.

    Only the pinned real-time threads are judged (SCHED_FIFO / RR allowed on half the cores or
    fewer), not the kernel's (one per core by design): those are the pipeline's. A real-time thread free to move (an audio server) that
    last ran on a busy core is not a problem.
    threads: daoSysInfo.SysInfo.threads() dicts; give 'all' (kernel=True) so that the sharing
    check sees every neighbour. ncores: the online cores.
      - 'error':   preempted (nivcswRate >= PREEMPT_RATE): something else ran on its core;
      - 'warning': another thread used more than SHARE_LOAD % of its core (the one it last
                   ran on).
    """
    out = {}
    by_core = {}
    for t in threads:
        by_core.setdefault(t["cpu"], []).append(t)
    for t in threads:
        if t["kernel"] or t["policy"] not in (1, 2) or t["ncpus"] == 0 or 2 * t["ncpus"] > ncores:
            continue
        if t["nivcswRate"] >= PREEMPT_RATE:
            out[t["tid"]] = ("error", "preempted %.0f/s" % t["nivcswRate"])
            continue
        others = [o for o in by_core.get(t["cpu"], []) if o["tid"] != t["tid"] and o["load"] > SHARE_LOAD]
        if others:
            o = max(others, key=lambda x: x["load"])
            more = " +%d" % (len(others) - 1) if len(others) > 1 else ""
            out[t["tid"]] = ("warning", "core %d shared with %s (%.0f%%)%s" % (t["cpu"], o["process"], o["load"], more))
    return out


def summary(cores, shown, notes, ngpus, gpu_status):
    """The one-line summary of a reading, as the viewers show it."""
    online = [c for c in cores if c["online"]]
    isolated = [c["id"] for c in cores if c["isolated"]]
    busy = sum(c["load"] for c in online) / max(1, len(online))
    errors = sum(1 for level, _ in notes.values() if level == "error")
    warnings = len(notes) - errors
    text = "%d cores, %.0f%% busy" % (len(online), busy)
    text += ", isolated: %s" % cpulist(isolated) if isolated else ", none isolated"
    text += " · %d threads shown" % shown
    if errors or warnings:
        text += " · %d preempted, %d sharing" % (errors, warnings)
    if not ngpus:
        text += " · " + (gpu_status or "no GPU")
    return text


def cpulist(ids):
    """[0, 1, 2, 5] -> "0-2,5"."""
    out = []
    i = 0
    while i < len(ids):
        j = i
        while j + 1 < len(ids) and ids[j + 1] == ids[j] + 1:
            j += 1
        out.append(str(ids[i]) if i == j else "%d-%d" % (ids[i], ids[j]))
        i = j + 1
    return ",".join(out)


def snapshot(s, shown=None):
    """The last reading of SysInfo s as a dict, ready for JSON: host, time, summary, cores,
    GPUs and every thread (the kernel's too), each with its finding ('level', 'note': '' when
    none). shown: what the viewer showed (e.g. 'pinned'), recorded as is."""
    cores = s.cores()
    threads = s.threads("all", kernel=True)
    notes = findings(threads, sum(1 for c in cores if c["online"]))
    for t in threads:
        level, note = notes.get(t["tid"], ("", ""))
        t["level"] = level
        t["note"] = note
    gpus = s.gpus()
    now = time.time()
    return {
        "host": socket.gethostname(),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
        "epoch": now,
        "shown": shown,
        "summary": summary(cores, len(threads), notes, len(gpus), s.gpu_status),
        "cores": cores,
        "gpus": gpus,
        "gpuStatus": s.gpu_status,
        "threads": sorted(threads, key=lambda t: -t["load"]),
    }


def _rounded(d):
    """d with its floats rounded to 2 decimals (ctypes' floats carry float32 noise)."""
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in d.items()}


def default_path():
    """$DAODATA (or the current directory)/daoSysInfo_<host>_<YYYYmmdd_HHMMSS>.json."""
    folder = os.environ.get("DAODATA") or os.getcwd()
    name = "daoSysInfo_%s_%s.json" % (socket.gethostname(), time.strftime("%Y%m%d_%H%M%S"))
    return os.path.join(folder, name)


def save(s, path=None, shown=None):
    """Writes snapshot(s) as JSON to path (default_path() when None); returns the path.
    One core, GPU or thread per line: readable, and easy to compare with diff."""
    path = path or default_path()
    snap = snapshot(s, shown)
    lines = ["{"]
    for key in ("host", "time", "epoch", "shown", "summary", "gpuStatus"):
        lines.append("  %s: %s," % (json.dumps(key), json.dumps(snap[key], ensure_ascii=False)))
    for key in ("cores", "gpus", "threads"):
        items = [("    " + json.dumps(_rounded(x), separators=(", ", ": "), ensure_ascii=False)) for x in snap[key]]
        body = ",\n".join(items)
        lines.append("  %s: [\n%s\n  ]%s" % (json.dumps(key), body, "," if key != "threads" else ""))
    lines.append("}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return path


if __name__ == "__main__":
    import sys
    with SysInfo() as s:
        s.update()
        time.sleep(1)
        s.update()
        if "--save" in sys.argv:
            i = sys.argv.index("--save")
            target = sys.argv[i + 1] if i + 1 < len(sys.argv) else None
            print("saved", save(s, target, shown="all"))
            sys.exit(0)
        for c in s.cores():
            print("cpu%-3d %5.1f%%%s%s" % (c["id"], c["load"], "  isolated" if c["isolated"] else "",
                                         "" if c["online"] else "  offline"))
        print("%6s %6s %-16s %-16s %3s %-5s %3s %6s %8s %s" % ("pid", "tid", "process", "thread", "cpu",
                                                             "pol", "pri", "load%", "invol/s", "affinity"))
        for t in s.threads():
            print("%6d %6d %-16s %-16s %3d %-5s %3d %6.1f %8.1f %s" % (
                t["pid"], t["tid"], t["process"][:16], t["name"][:16], t["cpu"], t["policyName"],
                t["priority"], t["load"], t["nivcswRate"], t["affinity"]))
        for g in s.gpus():
            power = "%.0f W" % (g["power"] / 1000) if g["power"] >= 0 else "power ?"
            print("GPU%d %s: %.0f%%, %d/%d MiB, %d C, SM %d MHz, %s%s" % (
                g["index"], g["name"], g["util"], g["memUsed"] >> 20, g["memTotal"] >> 20, g["temperature"],
                g["smClock"], power, ", " + ", ".join(g["throttleReasons"]) if g["throttleReasons"] else ""))
        if s.gpu_status:
            print(s.gpu_status)
