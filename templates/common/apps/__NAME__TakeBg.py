#!/usr/bin/env python3
"""
__NAME__TakeBg.py {wfs|sci} [nframes] — average N frames into the background SHM.

Writes the running progress (0-100) into __NAME__WfsBgPercent / __NAME__SciBgPercent
so a GUI can show it.
"""
import argparse

import dao
import numpy as np

TARGETS = {
    'wfs': ('/tmp/__NAME__WfsRaw.im.shm', '/tmp/__NAME__WfsBg.im.shm',
            '/tmp/__NAME__WfsBgPercent.im.shm'),
    'sci': ('/tmp/__NAME__SciImg.im.shm', '/tmp/__NAME__SciBg.im.shm',
            '/tmp/__NAME__SciBgPercent.im.shm'),
}

EXAMPLES = """examples:
  __NAME__TakeBg.py                  the WFS background, 100 frames (light off first)
  __NAME__TakeBg.py sci 500          the science camera's, 500 frames
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('which', nargs='?', choices=tuple(TARGETS), default='wfs', help='the camera (default wfs)')
    ap.add_argument('nframes', nargs='?', type=int, default=100, help='frames averaged (default 100)')
    args = ap.parse_args()
    which, n = args.which, args.nframes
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
