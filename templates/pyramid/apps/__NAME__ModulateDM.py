#!/usr/bin/env python3
"""
__NAME__ModulateDM.py <freq_hz> <amp> [mode] — sinusoidal DM modulation.

Continuously writes  amp * sin(2*pi*f*t) * M2A[:, mode]  into the disturbance DM
channel __NAME__DmCmd03 (summed into __NAME__DmCmd by daoShmCombiner). Ctrl-C to
stop; the channel is zeroed on exit. Useful for transfer-function measurements
or exciting the loop.
"""
import sys
import time

import dao
import numpy as np

DIST = '/tmp/__NAME__DmCmd03.im.shm'
M2A = '/tmp/__NAME__M2A.im.shm'


def main():
    freq = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0
    amp = float(sys.argv[2]) if len(sys.argv) > 2 else 0.05
    mode = int(sys.argv[3]) if len(sys.argv) > 3 else 1

    dist = dao.shm(DIST)
    shape = dist.get_data().shape
    vec = np.asarray(dao.shm(M2A).get_data())[:, mode].reshape(shape).astype(np.float32)

    print(f'__NAME__: modulating mode {mode} at {freq} Hz, amp {amp}  (Ctrl-C to stop)')
    t0 = time.perf_counter()
    try:
        while True:
            t = time.perf_counter() - t0
            dist.set_data((amp * np.sin(2 * np.pi * freq * t) * vec).astype(np.float32))
            time.sleep(1.0 / max(20 * freq, 200))
    except KeyboardInterrupt:
        dist.set_data(np.zeros(shape, dtype=np.float32))
        print('\nstopped, disturbance channel zeroed')


if __name__ == '__main__':
    main()
