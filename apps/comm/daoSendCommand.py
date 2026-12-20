#!/usr/bin/env python3
"""Send a command to a DAO component (daoComponent) over its ZeroMQ command
interface and log the reply.

commands:
  EXEC           state change: Init, Stop, Enable, Disable, Run, Idle, Recover
  SETUP, UPDATE  not implemented
  PING           return the PID if alive
  STATE          return the state
  SET_LOG_LEVEL  TRACE, DEBUG, INFO, WARNING, ERROR, FATAL
  QUERY          query the value of a variable
  DUMP           call the component user_dump
  OTHER          call the component user_process_other(string)

examples:
  daoSendCommand.py -p 5555 -c PING
  daoSendCommand.py -i 192.168.1.10 -p 5555 -c EXEC -a Run
  daoSendCommand.py -p 5555 -c SET_LOG_LEVEL -a DEBUG
  daoSendCommand.py -p 5555 -c QUERY -a input_file
"""
import logging
import argparse


# Commands:
# EXEC state changes Init,Stop,Enable,Disable,Run,Idle,Recover
# SETUP - not implimented
# UPDATE -= not implimented
# PING - return PID if alive
# STATE - returns state
# SET_LOG_LEVEL accepts log level: TRACE, DEBUG,INFO,WARNING,ERROR ,FATAL
# QUERY - query a variables value
# DUMP - call user_dump user can either dump through log or with reply string
# OTHER - calls def user_process_other(self, string): to be overloaded if required

if __name__=="__main__":
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument('-i', '--ip',
                        dest='ip',
                        default='127.0.0.1',
                        help='IP address of the component (default: %(default)s)') 
    parser.add_argument('-p', '--port',
                        dest='port',
                        default='5555',
                        help='command port of the component (default: %(default)s)')
    parser.add_argument('-c', '--command',
                        dest='command',
                        default='PING',
                        help='command to send (default: %(default)s)')
    parser.add_argument('-a','--args',  dest = 'args', help='Additional arguments')

    # Parse the arguments
    args = parser.parse_args()

    from daoLog import daoLog
    from daoCommandIfce import daoCommandIfce
    logger = daoLog(__name__)
    log = logging.getLogger(__name__)
    log.setLevel(logging.TRACE)

    # Access the argument values
    ip = args.ip
    port = args.port
    command = args.command
    additional_args = args.args
    log.debug(f"{ip}:{port} {command} {additional_args}")
    ifce = daoCommandIfce(ip,port)

    # check command is a valid one
    if command == "EXEC":
        ret = ifce.Exec(additional_args)
    elif(command == "SETUP"):
        ret = ifce.Setup(additional_args)
    elif(command == "UPDATE"):
        ifce.Update(additional_args)
    elif(command == "PING"):
        ret = ifce.Ping(additional_args)
    elif(command == "STATE"):
        ifce.State(additional_args)
    elif(command == "SET_LOG_LEVEL"):
        ret = ifce.SetLogLevel(additional_args)
    elif(command == "QUERY"):
        ret = ifce.Query(additional_args)
    elif(command == "DUMP"):
        ret = ifce.Dump(additional_args)
    elif(command == "OTHER"):
        ret = ifce.Other(additional_args)
    else:
        ret = [1,"unknown command"]
        log.error(f"Unkown command: {command}")
        log.error(f"Commands: EXEC, SETUP, UPDATE, PING, STATE, SET_LOG_LEVEL, QUERY, DUMP, OTHER")

    if(ret[0] == 0):
        log.info(f"Success: {ret[1]}")
    else:
        log.error(f"Error: {ret[0]} : {ret[1]}")
