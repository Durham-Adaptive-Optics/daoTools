#!/usr/bin/env python3
"""Table of the dao log messages received from a log publisher (daoRecvLogs).

Press Start to connect to IP:Port; the messages are shown newest first, coloured by
level, and can be filtered by any column. At most --max-rows messages are kept.
"""
import argparse
import os
import sys
from PyQt5.QtWidgets import QApplication, QTableWidget, QTableWidgetItem, QTextEdit, QHBoxLayout, QVBoxLayout, QWidget, QPushButton, QLineEdit, QFormLayout, QLabel, QHeaderView
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtGui import QIcon
from daoRecvLogs import network_log

LEVEL_COLORS = {
    "WARNING": (QColor(255, 165, 0), None),
    "ERROR": (QColor(Qt.red), None),
    "CRITICAL": (QColor(Qt.darkRed), QColor(Qt.white)),
}
DEFAULT_COLOR = (QColor(Qt.green), None)


class TableWidget(QWidget):
    def __init__(self, ip="127.0.0.1", port="5555", max_rows=5000):
        super().__init__()
        self.max_rows = max(1, int(max_rows))

        self.log = network_log()
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.verticalHeader().setDefaultSectionSize(15)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)

        self.table.setHorizontalHeaderLabels([ "Timestamp", "Machine", "Name", "Log Level", "Message"])

        self.filter_name = QTextEdit()
        self.filter_name.setFixedHeight(30)
        self.filter_name_label = QLabel("Filter Name:")
        self.filter_timestamp = QTextEdit()
        self.filter_timestamp.setFixedHeight(30)
        self.filter_timestamp_label = QLabel("Filter Timestamp:")
        self.filter_machine = QTextEdit()
        self.filter_machine.setFixedHeight(30)
        self.filter_machine_label = QLabel("Filter Machine:")
        self.filter_log_level = QTextEdit()
        self.filter_log_level.setFixedHeight(30)
        self.filter_log_level_label = QLabel("Filter Log Level:")
        self.filter_message = QTextEdit()
        self.filter_message.setFixedHeight(30)
        self.filter_message_label = QLabel("Filter Message:")

        self.button_start = QPushButton("Start")
        self.button_stop  = QPushButton("Pause")
        self.button_clear = QPushButton("Clear")
        self.log_ip     = QLineEdit(str(ip))
        self.log_port   = QLineEdit(str(port))

        filter_label_layout = QHBoxLayout()
        filter_label_layout.addWidget(self.filter_timestamp_label)
        filter_label_layout.addWidget(self.filter_machine_label)
        filter_label_layout.addWidget(self.filter_name_label)
        filter_label_layout.addWidget(self.filter_log_level_label)
        filter_label_layout.addWidget(self.filter_message_label)

        filter_layout = QHBoxLayout()
        filter_layout.addWidget(self.filter_timestamp)
        filter_layout.addWidget(self.filter_machine)
        filter_layout.addWidget(self.filter_name)
        filter_layout.addWidget(self.filter_log_level)
        filter_layout.addWidget(self.filter_message)

        button_layout = QHBoxLayout()
        button_layout.addWidget(self.button_start)
        button_layout.addWidget(self.button_stop)
        button_layout.addWidget(self.button_clear)

        config_layout = QFormLayout()
        config_layout.addRow("IP:   ", self.log_ip)
        config_layout.addRow("Port: ", self.log_port)

        main_layout = QVBoxLayout()
        main_layout.addWidget(self.table)
        main_layout.addLayout(filter_label_layout)
        main_layout.addLayout(filter_layout)
        main_layout.addLayout(button_layout)
        main_layout.addLayout(config_layout)

        self.setLayout(main_layout)

        # Connect the textChanged signal from each input text box to the filter_table function
        self.filter_name.textChanged.connect(self.filter_table)
        self.filter_timestamp.textChanged.connect(self.filter_table)
        self.filter_machine.textChanged.connect(self.filter_table)
        self.filter_log_level.textChanged.connect(self.filter_table)
        self.filter_message.textChanged.connect(self.filter_table)

        # connect the buttons

        self.timer = QTimer(interval=100, timeout=self.updating)
        self.button_start.clicked.connect(self.button_start_clicked)
        self.button_stop.clicked.connect(self.button_stop_clicked)
        self.button_clear.clicked.connect(self.button_clear_clicked)

    def _filters(self):
        """The filter texts, in column order (timestamp, machine, name, level, message)."""
        return [self.filter_timestamp.toPlainText(), self.filter_machine.toPlainText(),
                self.filter_name.toPlainText(), self.filter_log_level.toPlainText(),
                self.filter_message.toPlainText()]

    def _apply_filter(self, rows, filters):
        """Hide the given rows that do not match every non-empty filter."""
        active = [(column, text) for column, text in enumerate(filters) if text]
        for i in rows:
            hidden = False
            for column, text in active:
                item = self.table.item(i, column)
                if item is None or text not in item.text():
                    hidden = True
                    break
            if self.table.isRowHidden(i) != hidden:
                self.table.setRowHidden(i, hidden)

    def filter_table(self):
        self._apply_filter(range(self.table.rowCount()), self._filters())

    def updating(self):
        """Move the received messages to the table, all at once (once per tick)."""
        batch = []
        while len(self.log.buffer) > 0:
            A = self.log.buffer.popleft()
            batch.append((A.time_stamp, A.machine, A.component_name, self.log.level2Text(A.log_level), A.log_message))
        if batch:
            self.add_data(batch[-self.max_rows:])

    def clear_table(self):
        self.table.setRowCount(0)

    def add_data(self, data):
        """Add data to the table (newest first), drop the oldest rows beyond max_rows,
        then resize the columns and filter the new rows once.

        data : List[Tuple[str, str, str, str, str]]
            List of tuples containing timestamp, machine, name, log_level, message,
            oldest first.
        """
        self.table.setUpdatesEnabled(False)
        try:
            count = len(data)
            for _ in range(count):
                self.table.insertRow(0)
            for i, row in enumerate(reversed(data)):
                background, foreground = LEVEL_COLORS.get(row[3], DEFAULT_COLOR)
                for j, val in enumerate(row):
                    item = QTableWidgetItem(str(val))
                    item.setBackground(background)
                    if foreground is not None:
                        item.setForeground(foreground)
                    self.table.setItem(i, j, item)
            if self.table.rowCount() > self.max_rows:
                self.table.setRowCount(self.max_rows)
            for column in range(self.table.columnCount()):
                self.table.resizeColumnToContents(column)
            self._apply_filter(range(count), self._filters())
        finally:
            self.table.setUpdatesEnabled(True)

    def button_start_clicked(self):
        # update text
        ip = self.log_ip.text()
        port = self.log_port.text()
        if not self.log.connected:
            self.button_start.setText("Stop")
            self.log.connect(ip, port)
            self.log.StartLogging()
            self.timer.start()
        else:
            self.button_start.setText("Start")
            self.log.disconnect()
            self.log.StopLogging()
            self.timer.stop()

    def button_stop_clicked(self):
        if self.log.connected:
            if self.timer.isActive():
                self.timer.stop()
                self.button_stop.setText("Resume")
            else:
                self.timer.start()
                self.button_stop.setText("Pause")

    def button_clear_clicked(self):
        # clear the screen
        self.clear_table()

def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  daoLogMonitor.py                          # then press Start (127.0.0.1:5555)
  daoLogMonitor.py --ip 192.168.1.20 --port 5555
  daoLogMonitor.py --max-rows 20000
""")
    parser.add_argument("--ip", default="127.0.0.1", help="log publisher address shown in the IP box (default: 127.0.0.1)")
    parser.add_argument("--port", default="5555", help="log publisher port shown in the Port box (default: 5555)")
    parser.add_argument("--max-rows", type=int, default=5000, help="number of messages kept in the table (default: 5000)")
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    table_widget = TableWidget(args.ip, args.port, args.max_rows)
    table_widget.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())

    