#!/usr/bin/env python3
"""ZeroMQ proxy for the DAO log messages: components publish their logs to
port 5558 (XSUB side) and the proxy republishes them on port 5559 (XPUB side),
where log readers subscribe. Ports are fixed. Runs until interrupted.

examples:
  daoProxyLog.py
  daoProxyLog.py &  daoLogToScreen.py -p 5559 -f /tmp/daoLogs.log
"""
import argparse
import sys


def main(argv=None):
    """Parse the command line and run the log proxy."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)

    import daoProxy
    # We defined 5558(sub) and 5559(pub) the port for the log message
    daoProxy.daoProxy(5558, 5559)
    return 0


if __name__ == '__main__':
    sys.exit(main())
