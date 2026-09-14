#!/usr/bin/env python3
"""
__NAME__SetCam.py {wfs|sci} {fps|gain|pgagain|hcg} <value>

Writes a value into the camera-control SHM interface
(__NAME__{Wfs,Sci}Cam{Fps,Gain,PgaGain,Hcg}). A real camera controller reads
these; the OOPAO twin ignores them. fps also updates __NAME__ClockFreq so the
loop rate follows on the next pipeline restart.
"""
import sys

import dao
import numpy as np

FIELD = {'fps': ('CamFps', np.float32), 'gain': ('CamGain', np.float32),
         'pgagain': ('CamPgaGain', np.float32), 'hcg': ('CamHcg', np.uint32)}


def main():
    which, field, value = sys.argv[1], sys.argv[2].lower(), float(sys.argv[3])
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
