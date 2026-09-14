#!/usr/bin/env python3
"""
__NAME__Flat.py {save|load|reset} — manage the static DM offset (__NAME__DmCmd02).

    save   write __NAME__DmCmd02 to $DAODATA/calibration/__NAME__Flat.npy
    load   set __NAME__DmCmd02 from that file
    reset  zero __NAME__DmCmd02
"""
import os
import sys

import dao
import numpy as np

FLAT = '/tmp/__NAME__DmCmd02.im.shm'
PATH = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__Flat.npy')


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'reset'
    shm = dao.shm(FLAT)
    if action == 'save':
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        np.save(PATH, shm.get_data())
        print(f'saved flat -> {PATH}')
    elif action == 'load':
        shm.set_data(np.load(PATH).astype(np.float32))
        print(f'loaded flat <- {PATH}')
    else:
        shm.set_data(shm.get_data() * 0)
        print('flat reset to zero')


if __name__ == '__main__':
    main()
