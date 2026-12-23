#!/usr/bin/env python3
"""__NAME__SetLoopGain.py <value> — set the leaky-integrator gain (__NAME__LoopGain)."""
import argparse

import dao
import numpy as np

EXAMPLES = """examples:
  __NAME__SetLoopGain.py 0.3          the default of the configuration (loop.gain)
  __NAME__SetLoopGain.py 0.5          a faster loop
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('value', type=float, help='the new gain')
    v = ap.parse_args().value
    dao.shm('/tmp/__NAME__LoopGain.im.shm').set_data(np.full((1, 1), v, dtype=np.float32))
    print(f'__NAME__: loop gain = {v}')


if __name__ == '__main__':
    main()
