#!/usr/bin/env python3
"""
__NAME__TwinLoadM2A.py — compute a default modes-to-actuator matrix with OOPAO
and write it into the pipeline's /tmp/__NAME__M2A.im.shm.

Overwrites __NAME__M2A with a modal basis (KL by default, Zernike with --zernike)
built from the twin model. The interaction matrix must then be measured again
(__NAME__Calibrate.py, which saves this basis with it).

    __NAME__TwinLoadM2A.py             # KL basis
    __NAME__TwinLoadM2A.py --zernike   # Zernike basis

Run __NAME__CreateShm.py (in the pipeline) first so the SHM exists.
"""
import argparse

from __NAME__TwinModel import build_model, write_m2a


EXAMPLES = """examples:
  __NAME__TwinLoadM2A.py                KL basis into __NAME__M2A
  __NAME__TwinLoadM2A.py --zernike      Zernike basis
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--zernike', action='store_true', help='Zernike basis instead of KL')
    args = ap.parse_args()

    model = build_model()
    write_m2a(model, kind='Zernike' if args.zernike else 'KL')
    print('a new basis: measure the interaction matrix again (__NAME__Calibrate.py), '
          'it saves the basis with it')


if __name__ == '__main__':
    main()
