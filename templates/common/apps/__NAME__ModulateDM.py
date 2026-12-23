#!/usr/bin/env python3
"""
__NAME__ModulateDM.py [freq_hz] [amp] [mode] [--max-rate HZ] — sinusoidal DM modulation.

Continuously writes  amp * sin(2*pi*f*t) * M2A[:, mode]  into the disturbance DM
channel __NAME__DmCmd03 (summed into __NAME__DmCmd by daoShmCombiner). Ctrl-C to
stop; the channel is zeroed on exit. Useful for transfer-function measurements
or exciting the loop.

Each write wakes the combiner and the processes reading __NAME__DmCmd: 20 samples
per period, at least 20 Hz, at most --max-rate (default 200 Hz) so that it does
not load the machine of the real-time loop. Above max-rate / 2 the sinusoid is
undersampled: raise --max-rate (to the loop rate at most) for high frequencies.
"""
import argparse
import time

import dao
import numpy as np

DIST = '/tmp/__NAME__DmCmd03.im.shm'
M2A = '/tmp/__NAME__M2A.im.shm'

EXAMPLES = """examples:
  __NAME__ModulateDM.py                    mode 1 at 10 Hz, amplitude 0.05
  __NAME__ModulateDM.py 5 0.1 3            mode 3 at 5 Hz, amplitude 0.1
  __NAME__ModulateDM.py 50 0.05 1 --max-rate 1000   50 Hz, 20 samples per period
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('freq', nargs='?', type=float, default=10.0, help='frequency [Hz] (default 10)')
    ap.add_argument('amp', nargs='?', type=float, default=0.05, help='amplitude (default 0.05)')
    ap.add_argument('mode', nargs='?', type=int, default=1, help='column of M2A (default 1)')
    ap.add_argument('--max-rate', type=float, default=200.0,
                    help='at most this many writes per second (default 200)')
    args = ap.parse_args()
    freq, amp, mode = args.freq, args.amp, args.mode
    if args.max_rate <= 0:
        ap.error('--max-rate must be positive')
    rate = min(max(20 * freq, 20.0), args.max_rate)
    if freq > rate / 2:
        print(f'__NAME__: warning: {freq} Hz sampled at {rate:g} Hz (undersampled: raise --max-rate)')

    dist = dao.shm(DIST)
    shape = dist.get_data().shape
    vec = np.asarray(dao.shm(M2A).get_data())[:, mode].reshape(shape).astype(np.float32)

    print(f'__NAME__: modulating mode {mode} at {freq} Hz, amp {amp}, {rate:g} writes/s'
          '  (Ctrl-C to stop)')
    period = 1.0 / rate
    t0 = next_t = time.perf_counter()
    try:
        while True:
            t = time.perf_counter() - t0
            dist.set_data((amp * np.sin(2 * np.pi * freq * t) * vec).astype(np.float32))
            next_t += period                          # on a fixed grid: no drift
            left = next_t - time.perf_counter()
            if left > 0:
                time.sleep(left)
            elif left < -period:                      # late (machine busy): no burst to catch up
                next_t = time.perf_counter()
    except KeyboardInterrupt:
        dist.set_data(np.zeros(shape, dtype=np.float32))
        print('\nstopped, disturbance channel zeroed')


if __name__ == '__main__':
    main()
