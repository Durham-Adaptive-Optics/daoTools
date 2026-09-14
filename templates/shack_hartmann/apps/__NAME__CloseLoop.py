#!/usr/bin/env python3
"""__NAME__CloseLoop.py — close the AO loop (__NAME__LoopEnable = 1)."""
import dao
import numpy as np

dao.shm('/tmp/__NAME__LoopEnable.im.shm').set_data(np.ones((1, 1), dtype=np.uint32))
print('__NAME__: loop CLOSED')
