#!/usr/bin/env python3
"""
__NAME__Ref.py {set|reset|save|load} [-n N] [--quiet] -- the reference slopes (__NAME__WfsRef).

The centroider (daoComputeCentroidRelativeRef) subtracts the reference slopes from
each sub-aperture's centroid: the signal is then zero for the wavefront the
reference was taken on.

    set    add the mean of N frames of the slopes to the reference, so the current
           wavefront gives zero (take it with the loop open on a flat wavefront,
           or closed on the wavefront to keep); saved, so the next __NAME__Start loads it
    reset  zero reference: slopes relative to the centre of each sub-aperture's box
    save   write __NAME__WfsRef to $DAODATA/calibration/__NAME__Ref.npy (set does it too)
    load   set __NAME__WfsRef from that file (nothing saved: says so, exit 0)

--quiet: no message when there is nothing to load (__NAME__Start uses it).
"""
import argparse
import os

import dao
import numpy as np

REF = '/tmp/__NAME__WfsRef.im.shm'
SIGNAL = '/tmp/__NAME__WfsSignal.im.shm'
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
    nSlopes = ref.get_data().size                       # x of each sub-aperture, then y
    if args.action == 'set':
        signal = dao.shm(SIGNAL)
        acc = np.zeros(nSlopes, dtype=np.float64)
        for _ in range(args.nframes):
            acc += signal.get_data(check=True).ravel()[:nSlopes]   # waits for each frame
        new = ref.get_data().ravel() + acc / args.nframes
        ref.set_data(new.astype(np.float32).reshape(ref.get_data().shape))
        save(ref)
        print(f'__NAME__: reference slopes set from {args.nframes} frames '
              f'(rms {np.sqrt(np.mean(new ** 2)):.3f} px), saved to {PATH}')
    elif args.action == 'reset':
        ref.set_data(np.zeros_like(ref.get_data()))
        print('__NAME__: reference slopes reset to zero')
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
            print(f'__NAME__: {PATH} is {data.shape}, the reference {ref.get_data().shape} '
                  '(other valid sub-apertures?): not loaded')
            return
        ref.set_data(data)
        print(f'__NAME__: reference loaded from {PATH}')


if __name__ == '__main__':
    main()
