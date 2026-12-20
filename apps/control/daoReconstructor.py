#!/usr/bin/env python3
"""Super basic reconstructor: waits for each new input frame and writes
output = recon @ input to the output SHM. Runs with nice 10 until Ctrl-C.

examples:
  daoReconstructor.py -i /tmp/slopes.im.shm -r /tmp/recon.im.shm -o /tmp/modes.im.shm
  daoReconstructor.py --input /tmp/wfs.im.shm --recon /tmp/cm.im.shm --output /tmp/dmCmd.im.shm
"""

import argparse
import sys


def main(argv=None):
    """Parse the command line and run the reconstruction loop."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", "--input", required=True, help="input vector SHM")
    parser.add_argument("-r", "--recon", required=True, help="reconstruction matrix SHM")
    parser.add_argument("-o", "--output", required=True, help="output vector SHM")
    args = parser.parse_args(argv)

    import os
    import numpy as np
    import dao
    os.nice(10)
    print('Super basic MVM script.')

    inputShm = dao.shm(args.input)
    reconShm = dao.shm(args.recon)
    outputShm = dao.shm(args.output)

    while 1:
        sys.stdout.write(f"\rprocessing frame {outputShm.get_counter()}")
        sys.stdout.flush()
        outputShm.set_data(np.matmul(reconShm.get_data(), inputShm.get_data(check=True)))


if __name__ == '__main__':
    sys.exit(main())
