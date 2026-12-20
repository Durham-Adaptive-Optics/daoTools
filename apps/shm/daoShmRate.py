#!/usr/bin/env python3

'''
 # @ Author: Thomas N. Davies
 # @ Company: Centre for Advanced Instrumentation, Durham University
 # @ Contact: thomas.n.davies@durham.ac.uk
 # @ Create Time: 2026-02-09 08:15:03
 # @ Description: Monitors and prints update rate of a DAO shared memory.
'''

import argparse as ap
import os
import sys
import time

# no BLAS needed: avoid numpy spawning one spinning thread per core at import
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
import dao  # noqa: E402

EPILOG = """\
The SHM is never opened: the frame counter (cnt0) is read from the file
header with dao.shm_info() at the start and end of each interval, and the
program sleeps in between, so it is safe to run next to a real-time loop.

examples:
  daoShmRate.py /tmp/cam.im.shm
  daoShmRate.py /tmp/dm1Cmd.im.shm -i 5
  daoShmRate.py --interval 0.5 /tmp/slopes.im.shm
"""


def read_cnt0(path):
    """Return (cnt0, monotonic time) of the SHM header, cnt0 None if not ready."""
    info = dao.shm_info(path)
    return (None if info is None else info['cnt0']), time.monotonic()


def log(name, text):
    """Print the rate line in place."""
    print(f"{name} @ {text}    ", end="\r", flush=True)


def main(argv=None):
    """Parse the command line and print the update rate until Ctrl-C."""
    app = ap.ArgumentParser(
        description="Monitor and print the update rate of a DAO shared memory.",
        epilog=EPILOG, formatter_class=ap.RawDescriptionHelpFormatter)
    app.add_argument("SHM", help="Dao Shared Memory to Monitor")
    app.add_argument("-i", "--interval", dest="interval", default=1.5, type=float,
                     help="Time duration to average shm updates over in s (default: %(default)s)")
    args = app.parse_args(argv)
    if args.interval <= 0:
        app.error("--interval must be > 0")

    log(args.SHM, "0.0 Hz")
    try:
        cnt0, t0 = read_cnt0(args.SHM)
        while 1:
            time.sleep(args.interval)
            cnt1, t1 = read_cnt0(args.SHM)
            if cnt0 is None or cnt1 is None:
                log(args.SHM, "not ready")
            elif cnt1 < cnt0:
                log(args.SHM, "counter reset")
            else:
                log(args.SHM, f"{(cnt1 - cnt0) / (t1 - t0):.1f} Hz")
            cnt0, t0 = cnt1, t1
    except KeyboardInterrupt:
        pass
    print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
