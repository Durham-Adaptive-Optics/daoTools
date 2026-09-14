#!/usr/bin/env python3
"""
__NAME__TwinSetAtm.py — toggle turbulence / set r0 in the running __NAME__ twin.

    __NAME__TwinSetAtm.py on
    __NAME__TwinSetAtm.py off
    __NAME__TwinSetAtm.py --r0 0.12
"""
import argparse
import sys

import dao
import numpy as np

ATM_ENABLE = '/tmp/__NAME__TwinAtmEnable.im.shm'
ATM_R0 = '/tmp/__NAME__TwinAtmR0.im.shm'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('state', nargs='?', choices=['on', 'off'])
    ap.add_argument('--r0', type=float, help='Fried parameter [m] @ 500 nm')
    args = ap.parse_args()

    if args.state is None and args.r0 is None:
        ap.error('give "on"/"off" and/or --r0')

    if args.state is not None:
        shm = dao.shm(ATM_ENABLE)
        shm.set_data(np.array([[1 if args.state == 'on' else 0]], dtype=np.uint32))
        print(f'atmosphere {args.state}')

    if args.r0 is not None:
        shm = dao.shm(ATM_R0)
        shm.set_data(np.array([[args.r0]], dtype=np.float32))
        print(f'r0 = {args.r0} m')


if __name__ == '__main__':
    main()
