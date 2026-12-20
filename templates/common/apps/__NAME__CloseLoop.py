#!/usr/bin/env python3
"""__NAME__CloseLoop.py — close the AO loop (__NAME__LoopEnable = 1)."""
import argparse

import dao
import numpy as np

EXAMPLES = """examples:
  __NAME__CloseLoop.py            close the loop
  __NAME__OpenLoop.py             open it again
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    dao.shm('/tmp/__NAME__LoopEnable.im.shm').set_data(np.ones((1, 1), dtype=np.uint32))
    print('__NAME__: loop CLOSED')


if __name__ == '__main__':
    main()
