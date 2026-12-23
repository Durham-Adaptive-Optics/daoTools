#!/usr/bin/env python3
"""
__NAME__Ref.py {set|reset|save|load} [-n N] [--quiet] -- the WFS reference (__NAME__WfsRef).

The intensity normalisation (daoCalIntensityNorm) subtracts the reference frame,
normalised by its own illuminated flux, from each normalised frame: the signal is
then zero for the wavefront the reference was taken on.

    set    reference = mean of N frames of __NAME__WfsRaw minus __NAME__WfsBg
           (take it with the loop open on a flat wavefront, or closed on the
           wavefront to keep); saved, so the next __NAME__Start loads it
    reset  zero reference
    save   write __NAME__WfsRef to $DAODATA/calibration/__NAME__Ref.npy (set does it too)
    load   set __NAME__WfsRef from that file (nothing saved: says so, exit 0)

--quiet: no message when there is nothing to load (__NAME__Start uses it).
"""
import argparse

import dao
import numpy as np

import daoToolsLib as lib
from __NAME__Paths import load_npy, save_npy, shm


EXAMPLES = """examples:
  __NAME__Ref.py set                    the mean of 50 frames as the reference, saved
  __NAME__Ref.py set -n 200             of 200 frames
  __NAME__Ref.py reset                  zero reference
  __NAME__Ref.py load                   the saved one
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=('set', 'reset', 'save', 'load'), nargs='?', default='set')
    ap.add_argument('-n', '--nframes', type=int, default=50, help='frames averaged by set')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    ref = dao.shm(shm('WfsRef'))
    shape = ref.get_data().shape
    if args.action == 'set':
        mean = lib.average(dao.shm(shm('WfsRaw')), args.nframes, skip=0)
        ref.set_data((mean - dao.shm(shm('WfsBg')).get_data()).astype(np.float32))
        path = save_npy('Ref', ref.get_data())
        print(f'__NAME__: reference set from {args.nframes} frames, saved to {path}')
    elif args.action == 'reset':
        ref.set_data(np.zeros(shape, dtype=np.float32))
        print('__NAME__: reference reset to zero')
    elif args.action == 'save':
        print(f'__NAME__: reference saved to {save_npy("Ref", ref.get_data())}')
    else:
        data = load_npy('Ref', shape, args.quiet, 'reference')
        if data is not None:
            ref.set_data(data)
            print('__NAME__: reference loaded')


if __name__ == '__main__':
    main()
