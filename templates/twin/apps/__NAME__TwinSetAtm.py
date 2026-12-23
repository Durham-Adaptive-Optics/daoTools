#!/usr/bin/env python3
"""
__NAME__TwinSetAtm.py — toggle turbulence / set r0 in the running __NAME__ twin.

    __NAME__TwinSetAtm.py on
    __NAME__TwinSetAtm.py off
    __NAME__TwinSetAtm.py --r0 0.12
    __NAME__TwinSetAtm.py --wind 15
    __NAME__TwinSetAtm.py --new-screen
"""
import argparse

import dao
import numpy as np

ATM_ENABLE = '/tmp/__NAME__TwinAtmEnable.im.shm'
ATM_R0 = '/tmp/__NAME__TwinAtmR0.im.shm'
ATM_WIND = '/tmp/__NAME__TwinAtmWind.im.shm'
ATM_SEED = '/tmp/__NAME__TwinAtmSeed.im.shm'


EXAMPLES = """examples:
  __NAME__TwinSetAtm.py on              turbulence on
  __NAME__TwinSetAtm.py --r0 0.12 --wind 15
  __NAME__TwinSetAtm.py --new-screen
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('state', nargs='?', choices=['on', 'off'])
    ap.add_argument('--r0', type=float, help='Fried parameter [m] @ 500 nm')
    ap.add_argument('--wind', type=float, help='wind speed [m/s] of the first layer (the others in ratio)')
    ap.add_argument('--new-screen', action='store_true', help='draw a new phase screen')
    args = ap.parse_args()

    if args.state is None and args.r0 is None and args.wind is None and not args.new_screen:
        ap.error('give "on"/"off", --r0, --wind or --new-screen')

    if args.state is not None:
        shm = dao.shm(ATM_ENABLE)
        shm.set_data(np.array([[1 if args.state == 'on' else 0]], dtype=np.uint32))
        print(f'atmosphere {args.state}')

    if args.r0 is not None:
        shm = dao.shm(ATM_R0)
        shm.set_data(np.array([[args.r0]], dtype=np.float32))
        print(f'r0 = {args.r0} m')

    if args.wind is not None:
        dao.shm(ATM_WIND).set_data(np.array([[args.wind]], dtype=np.float32))
        print(f'wind speed = {args.wind} m/s')

    if args.new_screen:
        shm = dao.shm(ATM_SEED)
        seed = int(np.asarray(shm.get_data()).ravel()[0]) + 1
        shm.set_data(np.array([[seed]], dtype=np.uint32))
        print(f'new phase screen (seed {seed})')


if __name__ == '__main__':
    main()
