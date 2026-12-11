#!/usr/bin/env python3
"""__NAME__SetLoopGain.py <value> — set the leaky-integrator gain."""
import sys

import dao
import numpy as np

v = float(sys.argv[1])
dao.shm('/tmp/__NAME__LoopGain.im.shm').set_data(np.full((1, 1), v, dtype=np.float32))
print(f'__NAME__: loop gain = {v}')
