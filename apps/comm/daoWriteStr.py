#!/usr/bin/env python3
"""Write a null-terminated string into a uint8 SHM (zero-padded to its size).

examples:
  daoWriteStr.py /tmp/loopSCmd.im.shm "status"
  daoWriteStr.py /tmp/camSCmd.im.shm "fps 1000"
"""
import argparse
import sys


def main(argv=None):
    """Parse the command line and write the string into the SHM."""
    parser = argparse.ArgumentParser(
        description="Write a null-terminated string into a uint8 SHM "
                    "(zero-padded to the SHM size, truncated if too long).",
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shm", help="SHM file to write (uint8 array)")
    parser.add_argument("command", help="string to write")
    args = parser.parse_args(argv)

    import dao
    import numpy as np
    print(f"{args.command} to {args.shm}")
    cmdShm = dao.shm(args.shm)
    # set_data needs the full SHM size: zero-pad the null-terminated string
    buf = np.zeros(cmdShm.get_data().size, dtype=np.uint8)
    raw = args.command.encode('utf8')[:buf.size - 1]
    buf[:len(raw)] = np.frombuffer(raw, dtype=np.uint8)
    cmdShm.set_data(buf)
    return 0


if __name__ == "__main__":
    sys.exit(main())
