#!/usr/bin/env python3
"""Print the null-terminated string stored in a uint8 SHM.

examples:
  daoReadStr.py /tmp/loopSRsp.im.shm
  daoReadStr.py /tmp/camSCmd.im.shm
"""
import argparse
import sys


def main(argv=None):
    """Parse the command line, read the SHM and print its string."""
    parser = argparse.ArgumentParser(
        description="Print the null-terminated string stored in a uint8 SHM.",
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shm", help="SHM file holding the string (uint8 array)")
    args = parser.parse_args(argv)

    import dao
    replyShm = dao.shm(args.shm)

    # Read uint8 array from SHM
    arr = replyShm.get_data()

    # Convert back to command string
    reply = bytes(arr).split(b'\0', 1)[0].decode('utf8')
    print(f"command = [{reply}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
