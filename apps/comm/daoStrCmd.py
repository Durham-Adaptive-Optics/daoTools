#!/usr/bin/env python3
"""Send a string command to a component through its command SHM
(/tmp/<name>SCmd.im.shm), wait 0.5 s and print the reply read from
/tmp/<name>SRsp.im.shm.

examples:
  daoStrCmd.py loop status
  daoStrCmd.py cam "fps 1000"
"""
import argparse
import sys
import time


def main(argv=None):
    """Parse the command line, send the command and print the reply."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shmName",
                        help="component name: uses /tmp/<shmName>SCmd.im.shm "
                             "and /tmp/<shmName>SRsp.im.shm")
    parser.add_argument("command", help="command string to send")
    args = parser.parse_args(argv)

    import dao
    import numpy as np
    dao.setLogLevel(0)
    cmdShm = dao.shm(f"/tmp/{args.shmName}SCmd.im.shm")
    replyShm = dao.shm(f"/tmp/{args.shmName}SRsp.im.shm")
    print(f"Writing {args.command}")
    # set_data needs the full SHM size: zero-pad the null-terminated string
    buf = np.zeros(cmdShm.get_data().size, dtype=np.uint8)
    raw = args.command.encode('utf8')[:buf.size - 1]
    buf[:len(raw)] = np.frombuffer(raw, dtype=np.uint8)
    cmdShm.set_data(buf)
    time.sleep(0.5)
    # Read uint8 array from SHM
    arr = replyShm.get_data()
    # Convert back to command string
    reply = bytes(arr).split(b'\0', 1)[0].decode('utf8')
    print(f"{reply}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
