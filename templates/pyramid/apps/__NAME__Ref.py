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
import os

import dao
import numpy as np

REF = '/tmp/__NAME__WfsRef.im.shm'
RAW = '/tmp/__NAME__WfsRaw.im.shm'
BG = '/tmp/__NAME__WfsBg.im.shm'
PATH = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__Ref.npy')


def save(ref):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    np.save(PATH, ref.get_data())


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('action', choices=('set', 'reset', 'save', 'load'), nargs='?', default='set')
    ap.add_argument('-n', '--nframes', type=int, default=50, help='frames averaged by set')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    ref = dao.shm(REF)
    if args.action == 'set':
        raw = dao.shm(RAW)
        acc = np.zeros(ref.get_data().shape, dtype=np.float64)
        for _ in range(args.nframes):
            acc += raw.get_data(check=True)              # waits for each new frame
        acc = acc / args.nframes - dao.shm(BG).get_data()
        ref.set_data(acc.astype(np.float32))
        save(ref)
        print(f'__NAME__: reference set from {args.nframes} frames, saved to {PATH}')
    elif args.action == 'reset':
        ref.set_data(np.zeros_like(ref.get_data()))
        print('__NAME__: reference reset to zero')
    elif args.action == 'save':
        save(ref)
        print(f'__NAME__: reference saved to {PATH}')
    else:
        if not os.path.exists(PATH):
            if not args.quiet:
                print(f'__NAME__: no reference saved ({PATH})')
            return
        data = np.load(PATH).astype(np.float32)
        if data.shape != ref.get_data().shape:
            print(f'__NAME__: {PATH} is {data.shape}, the reference {ref.get_data().shape}: not loaded')
            return
        ref.set_data(data)
        print(f'__NAME__: reference loaded from {PATH}')


if __name__ == '__main__':
    main()
