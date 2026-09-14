#!/usr/bin/env python3
"""
__NAME__Ref.py {set|reset|save|load} — manage the WFS reference (__NAME__WfsRef).

    set    copy the current __NAME__WfsRaw frame into __NAME__WfsRef
    reset  zero __NAME__WfsRef
    save   write __NAME__WfsRef to $DAODATA/calibration/__NAME__Ref.npy
    load   set __NAME__WfsRef from that file
"""
import os
import sys

import dao
import numpy as np

REF = '/tmp/__NAME__WfsRef.im.shm'
RAW = '/tmp/__NAME__WfsRaw.im.shm'
PATH = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__Ref.npy')


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'set'
    ref = dao.shm(REF)
    if action == 'set':
        ref.set_data(dao.shm(RAW).get_data().astype(np.float32))
        print('reference set from current frame')
    elif action == 'reset':
        ref.set_data(ref.get_data() * 0)
        print('reference reset')
    elif action == 'save':
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        np.save(PATH, ref.get_data())
        print(f'saved ref -> {PATH}')
    elif action == 'load':
        ref.set_data(np.load(PATH).astype(np.float32))
        print(f'loaded ref <- {PATH}')


if __name__ == '__main__':
    main()
