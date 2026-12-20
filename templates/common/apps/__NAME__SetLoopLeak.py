#!/usr/bin/env python3
"""__NAME__SetLoopLeak.py <value> — set the leaky-integrator leak (__NAME__LoopLeak)."""
import argparse

import dao
import numpy as np

EXAMPLES = """examples:
  __NAME__SetLoopLeak.py 0.99         forget faster
  __NAME__SetLoopLeak.py 0.999        the default of the configuration (loop.leak)
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('value', type=float, help='the new leak')
    v = ap.parse_args().value
    dao.shm('/tmp/__NAME__LoopLeak.im.shm').set_data(np.full((1, 1), v, dtype=np.float32))
    print(f'__NAME__: loop leak = {v}')


if __name__ == '__main__':
    main()
