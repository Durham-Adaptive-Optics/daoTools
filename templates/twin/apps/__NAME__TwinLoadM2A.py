#!/usr/bin/env python3
"""
__NAME__TwinLoadM2A.py — compute a default modes-to-actuator matrix with OOPAO
and write it into the pipeline's /tmp/__NAME__M2A.im.shm.

The pipeline ships M2A zero-filled; this fills it with a real modal basis (KL by
default, Zernike with --zernike) built from the twin model. The modal loop then
does something sensible as soon as a real I2M is available.

    __NAME__TwinLoadM2A.py             # KL basis
    __NAME__TwinLoadM2A.py --zernike   # Zernike basis

Run __NAME__CreateShm.py (in the pipeline) first so the SHM exists.
"""
import argparse

from __NAME__TwinModel import build_model, write_m2a


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--zernike', action='store_true', help='Zernike basis instead of KL')
    args = ap.parse_args()

    model = build_model()
    write_m2a(model, kind='Zernike' if args.zernike else 'KL')


if __name__ == '__main__':
    main()
