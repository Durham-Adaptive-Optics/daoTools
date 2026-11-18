#!/usr/bin/env python3
"""
__NAME__ValidPix.py [-n N] [--threshold 0.5] [--show] [--reset]

Measure the valid sub-apertures of the Shack-Hartmann from their flux and save
them to $DAODATA/calibration/__NAME__ValidSuba.npy (nbSuba x nbSuba). The number of
valid sub-apertures sets the size of the slopes and of the I2M, so they take
effect at the next __NAME__Start (which recreates the SHMs), and the I2M and the
reference slopes must be measured again.

    default   mean of N frames of __NAME__WfsRaw minus __NAME__WfsBg, summed over each
              sub-aperture; valid when above threshold x the brightest one's flux
    --show    print the mask, do not save it
    --reset   delete the saved mask: the circular pupil of the config at the next start
"""
import argparse
import os

import dao
import numpy as np
import yaml

DAODATA = os.getenv('DAODATA', os.getcwd())
RAW = '/tmp/__NAME__WfsRaw.im.shm'
BG = '/tmp/__NAME__WfsBg.im.shm'
PATH = os.path.join(DAODATA, 'calibration', '__NAME__ValidSuba.npy')
CONFIG_PATH = os.path.join(DAODATA, 'config', '__NAME__.yaml')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--nframes', type=int, default=100)
    ap.add_argument('--threshold', type=float, default=0.5,
                    help='fraction of the brightest sub-aperture flux')
    ap.add_argument('--show', action='store_true', help='do not save')
    ap.add_argument('--reset', action='store_true', help='delete the saved mask')
    args = ap.parse_args()

    if args.reset:
        if os.path.exists(PATH):
            os.remove(PATH)
        print(f'__NAME__: {PATH} removed: the config pupil at the next __NAME__Start')
        return

    with open(CONFIG_PATH) as f:
        w = yaml.safe_load(f)['wfs']
    nb, b = w['nbSuba'], w['subaSize']
    raw = dao.shm(RAW)
    acc = np.zeros(raw.get_data().shape, dtype=np.float64)
    for _ in range(args.nframes):
        acc += raw.get_data(check=True)
    acc = acc / args.nframes - dao.shm(BG).get_data()
    flux = acc[:nb * b, :nb * b].reshape(nb, b, nb, b).sum(axis=(1, 3))
    mask = flux > args.threshold * flux.max() if flux.max() > 0 else np.zeros_like(flux, bool)
    n = int(mask.sum())
    print(f'__NAME__: {n} valid sub-apertures of {nb}x{nb}')
    for row in mask:
        print('  ' + ''.join('#' if v else '.' for v in row))
    if n == 0:
        raise SystemExit('no light: is the WFS lit (twin or camera running)?')
    if args.show:
        return
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    np.save(PATH, mask.astype(np.uint8))
    print(f'saved {PATH}: restart (__NAME__Start), then take the reference (__NAME__Ref.py set) '
          'and calibrate again (__NAME__Calibrate.py)')


if __name__ == '__main__':
    main()
