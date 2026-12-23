#!/usr/bin/env python3
"""
__NAME__SetCam.py {wfs|sci} {fps|gain|pgagain|hcg} <value>

Writes a value into the camera-control SHM interface
(__NAME__{Wfs,Sci}Cam{Fps,Gain,PgaGain,Hcg}). A real camera controller reads
these; the OOPAO twin ignores them. fps also updates __NAME__ClockFreq so the
loop rate follows on the next pipeline restart.
"""
import argparse

import dao
import numpy as np

FIELD = {'fps': ('CamFps', np.float32), 'gain': ('CamGain', np.float32),
         'pgagain': ('CamPgaGain', np.float32), 'hcg': ('CamHcg', np.uint32)}

EXAMPLES = """examples:
  __NAME__SetCam.py wfs fps 1000     the WFS camera at 1 kHz (and __NAME__ClockFreq)
  __NAME__SetCam.py sci gain 2.5
  __NAME__SetCam.py wfs hcg 1        high conversion gain on
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('which', choices=('wfs', 'sci'), help='the camera')
    ap.add_argument('field', type=str.lower, choices=tuple(FIELD), help='the setting')
    ap.add_argument('value', type=float)
    args = ap.parse_args()
    which, field, value = args.which, args.field, args.value
    cam = 'Wfs' if which == 'wfs' else 'Sci'
    name, dt = FIELD[field]
    dao.shm(f'/tmp/__NAME__{cam}{name}.im.shm').set_data(
        np.full((1, 1), value, dtype=dt))
    if field == 'fps' and which == 'wfs':
        dao.shm('/tmp/__NAME__ClockFreq.im.shm').set_data(
            np.full((1, 1), value, dtype=np.float32))
    print(f'__NAME__ {cam} camera {field} = {value}')


if __name__ == '__main__':
    main()
