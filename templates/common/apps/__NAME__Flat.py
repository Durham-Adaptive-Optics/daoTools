#!/usr/bin/env python3
"""
__NAME__Flat.py {save|load|reset} [--quiet] -- the static DM offset (__NAME__DmCmd02).

    save   write __NAME__DmCmd02 to $DAODATA/calibration/__NAME__Flat.npy
    load   set __NAME__DmCmd02 from that file (nothing saved yet: says so, exit 0)
    reset  zero __NAME__DmCmd02

--quiet: no message when there is nothing to load (__NAME__Start uses it).
"""
import argparse

import dao
import numpy as np

from __NAME__Paths import load_npy, save_npy, shm


EXAMPLES = """examples:
  __NAME__Flat.py save                  keep the current DmCmd02 as the flat
  __NAME__Flat.py load                  apply the saved flat
  __NAME__Flat.py reset                 zero offset
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=('save', 'load', 'reset'), nargs='?', default='reset')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    flat = dao.shm(shm('DmCmd02'))
    if args.action == 'save':
        print(f'__NAME__: flat saved to {save_npy("Flat", flat.get_data())}')
    elif args.action == 'load':
        data = load_npy('Flat', flat.get_data().shape, args.quiet, 'flat')
        if data is not None:
            flat.set_data(data)
            print('__NAME__: flat loaded')
    else:
        flat.set_data(np.zeros_like(flat.get_data()))
        print('__NAME__: flat reset to zero')


if __name__ == '__main__':
    main()
