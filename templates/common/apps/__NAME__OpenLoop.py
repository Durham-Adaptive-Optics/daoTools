#!/usr/bin/env python3
"""__NAME__OpenLoop.py — open the AO loop (__NAME__LoopEnable = 0)."""
import argparse

import dao
import numpy as np

EXAMPLES = """examples:
  __NAME__OpenLoop.py             open the loop
  __NAME__CloseLoop.py            close it again
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    dao.shm('/tmp/__NAME__LoopEnable.im.shm').set_data(np.zeros((1, 1), dtype=np.uint32))
    print('__NAME__: loop OPEN')


if __name__ == '__main__':
    main()
