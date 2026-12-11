#!/usr/bin/env python3
"""__NAME__OpenLoop.py — open the AO loop (__NAME__LoopEnable = 0)."""
import dao
import numpy as np

dao.shm('/tmp/__NAME__LoopEnable.im.shm').set_data(np.zeros((1, 1), dtype=np.uint32))
print('__NAME__: loop OPEN')
