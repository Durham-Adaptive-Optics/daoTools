#!/usr/bin/env python3
"""
__NAME__Flat.py {save|load|reset} [--quiet] -- the static DM offset (__NAME__DmCmd02).

    save   write __NAME__DmCmd02 to $DAODATA/calibration/__NAME__Flat.npy
    load   set __NAME__DmCmd02 from that file (nothing saved yet: says so, exit 0)
    reset  zero __NAME__DmCmd02

--quiet: no message when there is nothing to load (__NAME__Start uses it).
"""
import argparse
import os

import dao
import numpy as np

FLAT = '/tmp/__NAME__DmCmd02.im.shm'
PATH = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__Flat.npy')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=('save', 'load', 'reset'), nargs='?', default='reset')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    shm = dao.shm(FLAT)
    if args.action == 'save':
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        np.save(PATH, shm.get_data())
        print(f'__NAME__: flat saved to {PATH}')
    elif args.action == 'load':
        if not os.path.exists(PATH):
            if not args.quiet:
                print(f'__NAME__: no flat saved ({PATH}), DM channel 02 left as it is')
            return
        flat = np.load(PATH).astype(np.float32)
        if flat.shape != shm.get_data().shape:
            print(f'__NAME__: {PATH} is {flat.shape}, the DM {shm.get_data().shape}: not loaded')
            return
        shm.set_data(flat)
        print(f'__NAME__: flat loaded from {PATH}')
    else:
        shm.set_data(np.zeros_like(shm.get_data()))
        print('__NAME__: flat reset to zero')


if __name__ == '__main__':
    main()
