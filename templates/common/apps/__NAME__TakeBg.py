#!/usr/bin/env python3
"""
__NAME__TakeBg.py {wfs|sci} [nframes] — average N frames into the background SHM.

Writes the running progress (0-100) into __NAME__WfsBgPercent / __NAME__SciBgPercent
so a GUI can show it.
"""
import sys

import dao
import numpy as np

TARGETS = {
    'wfs': ('/tmp/__NAME__WfsRaw.im.shm', '/tmp/__NAME__WfsBg.im.shm',
            '/tmp/__NAME__WfsBgPercent.im.shm'),
    'sci': ('/tmp/__NAME__SciImg.im.shm', '/tmp/__NAME__SciBg.im.shm',
            '/tmp/__NAME__SciBgPercent.im.shm'),
}


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else 'wfs'
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    src_p, dst_p, prog_p = TARGETS[which]
    src, dst, prog = dao.shm(src_p), dao.shm(dst_p), dao.shm(prog_p)

    acc = np.zeros(src.get_data().shape, dtype=np.float64)
    for i in range(n):
        acc += src.get_data(check=True).astype(np.float64)
        prog.set_data(np.full((1, 1), int(100 * (i + 1) / n), dtype=np.uint32))
    dst.set_data((acc / n).astype(dst.get_data().dtype))
    print(f'{which} background: averaged {n} frames')


if __name__ == '__main__':
    main()
