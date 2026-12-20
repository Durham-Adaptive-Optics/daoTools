#!/usr/bin/env python3
"""Supervisor widget: one row per dao process (tmux session + command interface)
with its state and PID, launch/kill/xterm and command menus.

Run directly, it shows a demo supervisor for a daoCentroidSH.py process whose
command interface listens on 127.0.0.1:5557 (tmux session CentroidSH).
"""
import argparse
import os
import sys
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget, QHBoxLayout, QLabel, QComboBox, QVBoxLayout, QLineEdit, QPushButton
from PyQt5.QtGui import QIcon
from daoCommandIfce import daoCommandIfce
import daoLaunch
from dataclasses import dataclass
import threading
import logging
from daoLog import daoLog
from typing import Union


@dataclass
class Process:
    name:       str
    exe:        str
    tmuxname:   str
    port:       int
    machine:    Union [str, None] = None
    user:       Union [str, None] = None
    args:       Union [str, None] = None
    state:      str = "Unknown"
    pid:        int = 0

class ProcessWidget(QWidget):
    # emitted by check_update (possibly from a worker thread): the labels are
    # updated in the GUI thread
    labels_changed = pyqtSignal()

    def __init__(self, process, parent=None, name=__name__):
        super().__init__(parent)
        self.labels_changed.connect(self.update_labels)
        self.log = logging.getLogger(name)
        self.process = process
        if process.machine is None:
            process.machine = '127.0.0.1'
        self.connect_string = f'{self.process.machine}:{self.process.port}'
        self.commandIfce = daoCommandIfce(self.process.machine, self.process.port)

        self.user_dispay = self.process.user or ""
        self.layout = QHBoxLayout()

        self.label_name    = QLabel(f"{self.process.name}")
        self.label_exe     = QLabel(f"{self.process.exe}")
        self.label_machine = QLabel(f"{self.user_dispay} - {self.process.machine}:{self.process.port}")
        self.label_tmux    = QLabel(f"{self.process.tmuxname}")
        self.label_state   = QLabel(f"{self.process.state}")
        self.label_pid     = QLabel(f"{self.process.pid}")
        self.button_xterm = QPushButton("Open xterm")
        self.button_xterm.clicked.connect(self.open_xterm)

        self.dropdown_command = QComboBox()
        self.dropdown_command.addItems(["EXEC","SETUP","UPDATE", "PING","STATE", "SET_LOG_LEVEL", "DUMP", "QUERY", "OTHER"])
        self.dropdown_command.activated[str].connect(self.command_on_activated)

        self.dropdown_state = QComboBox()
        self.dropdown_state.addItems(["Init", "Stop", "Enable", "Disable", "Run", "Idle", "Recover"])
        self.dropdown_state.activated[str].connect(self.state_on_activated)

        self.dropdown_launch = QComboBox()
        self.dropdown_launch.addItems(["launch", "kill", "xterm"])
        self.dropdown_launch.activated[str].connect(self.launch_on_activated)

        self.ArgumentInput  = QLineEdit("args")

        self.layout.addWidget(self.dropdown_launch)
        self.layout.addWidget(self.label_name)
        self.layout.addWidget(self.label_exe)
        self.layout.addWidget(self.label_machine)
        self.layout.addWidget(self.label_tmux)
        self.layout.addWidget(self.label_state)
        self.layout.addWidget(self.label_pid)
        self.layout.addWidget(self.dropdown_state)
        self.layout.addWidget(self.dropdown_command)
        self.layout.addWidget(self.ArgumentInput)
        self.layout.addWidget(self.button_xterm)
        self.setLayout(self.layout)

        threading.Thread(target = self.check_update, daemon=True).start()

    # function to see if alive and what state and to update labels accordingly.
    def check_update(self):
        #  check tmux session alive...
        print(f"Checking if tmux {self.process.tmuxname} is alive")
        if(daoLaunch.check_tmux_session(tmuxname=self.process.tmuxname, user=self.process.user, machine=self.process.machine)):
            # tmux session alive send ping command to confirm
            print("pinging process")
            status, payload = self.commandIfce.Ping("")
            if(status == 0):
                print("process alive: ")
                self.process.pid = payload
                print("checking process State")
                status, payload = self.commandIfce.State("")
                if(status == 0):
                    self.process.state = payload
            elif(status == 1):
                print("Process failed")
            else:
                print("Process timed out")
        else:
            print("tmux session not running:")
            self.process.state="Unknown"
            self.process.pid = 0

        # Qt widgets may only be touched from the GUI thread
        self.labels_changed.emit()

    def open_xterm(self):
        daoLaunch.launch_xterm(machine=self.process.machine,user=self.process.user,tmux=self.process.tmuxname)

    def update_labels(self):
        self.label_state.setText(f"{self.process.state}")
        self.label_pid.setText(f"{self.process.pid}")

    def command_on_activated(self, text):
        args = self.ArgumentInput.text()
        if text == "EXEC":
            status, payload = self.commandIfce.Exec(args)
            if(status == 0):
                self.log.info("Successful")
        elif text == "SETUP":
            status, payload = self.commandIfce.Setup(args)
            if(status == 0):
                self.log.info("Successful")
        elif text == "UPDATE":
            status, payload = self.commandIfce.Update(args)
        elif text == "PING":
            status, payload = self.commandIfce.Ping(args)
            if(status == 0):
                self.log.info("Successful")
                self.process.pid = payload
                self.log.info(f"PID: {payload}")
        elif text == "STATE":
            status, payload = self.commandIfce.State(args)
            if(status == 0):
                self.process.state = payload
        elif text == "SET_LOG_LEVEL":
            status, payload = self.commandIfce.SetLogLevel(args)
        elif text == "DUMP":
            status, payload = self.commandIfce.Dump(args)
            if(status == 0):
                print(payload)
        elif text == "QUERY":
            status, payload = self.commandIfce.Query(args)
            if(status == 0):
                print(payload)
        elif text == "OTHER":
            status, payload = self.commandIfce.Other(args)
        
        self.check_update()


    def state_on_activated(self, text):
        status, payload = self.commandIfce.Exec(text)
        if(status == 0):
            self.log.info("Sucessful")
            self.check_update()
        else:
            self.log.warning(payload)

    def launch_on_activated(self, text):
        self.log.trace(f"mangae_process: {text}")
        daoLaunch.manage_process(text, 
                                tmuxname = self.process.tmuxname,
                                user=self.process.user,
                                machine=self.process.machine,
                                processExe=self.process.exe,
                                processArgs=self.process.args)
        self.check_update()


class SupervisorWidget(QWidget):
    def __init__(self, process, parent=None, name=__name__):
        super().__init__(parent)
        self.process_list = process
        # Create a vertical layout
        self.layout = QVBoxLayout()
        # Add items to the layout
        for proc in self.process_list:
            self.layout.addWidget(ProcessWidget(proc, name=name))
        # Set the layout for the widget
        self.setLayout(self.layout)



if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  daoProcessWidget.py              # demo supervisor (CentroidSH on port 5557)
  python3 -c "from daoProcessWidget import Process, SupervisorWidget"   # use as a module
""")
    parser.parse_args()
    app = QApplication(sys.argv[:1])
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    logger = daoLog(__name__)

    process1 = Process( "Process 1",
                        "daoPixCal.py",
                        "pixCal",
                        5556)
    process2 = Process( "Process 2",
                        "daoCentroidSH.py",
                        "CentroidSH",
                        5557)
    process_list = [process2]
    supervisor_widget = SupervisorWidget(process_list, name=__name__)
    supervisor_widget.show()
    sys.exit(app.exec_())