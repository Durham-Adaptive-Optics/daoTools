"""
daoSysInfoWidgets.py -- the "System" panel of the DAO viewers: cores, threads, GPUs (PyQt5).

Shows what libdaoSysInfo reads (daoSysInfo.py), refreshed once a second while it is shown:

  - the cores, as load bars (htop style); isolated cores (isolcpus) are marked;
  - the threads (real-time or pinned by default; real-time only or all on demand, the kernel's
    threads on demand), sortable, with what to look at in red / amber:
      * a real-time thread preempted (involuntary context switches): something else runs on
        its core;
      * a real-time thread sharing its core with another busy thread;
  - the NVIDIA GPUs: utilisation, memory, temperature, clocks, power, why they throttle;
  - save: the last reading as JSON (daoSysInfo.save), every thread with its note.

    from daoSysInfoWidgets import SysInfoPanel
    panel = SysInfoPanel(light=False)
    tabs.addTab(panel, "System")
    panel.start()     # when the tab is shown (reads once a second)
    panel.stop()      # when it is hidden: nothing is read

The analysis (findings) and the saving are in daoSysInfo.py, without Qt, so that tools
without a display can use them too.
"""
import math

from PyQt5.QtCore import QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSizePolicy, QSplitter,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget
)

import daoSysInfo

from daoSysInfo import PREEMPT_RATE, SHARE_LOAD, findings  # noqa: F401 (the analysis, without Qt)


def load_color(load, light):
    """The colour of a load bar: green, amber above 60 %, red above 90 %."""
    if load > 90:
        return QColor("#d64541") if light else QColor("#e5534b")
    if load > 60:
        return QColor("#c99a2e") if light else QColor("#d4a72c")
    return QColor("#2f9e55") if light else QColor("#3fae63")


class CoreBars(QWidget):
    """The cores as load bars, "12 i [|||||     ] 45%", in as many columns as fit the width
    (each at least COLUMN_WIDTH pixels), so that the rows stay few.

    An isolated core has an "i" and its number in the accent colour, a nohz_full one an "n";
    an offline core reads "off".
    """

    COLUMN_WIDTH = 220

    def __init__(self, light=False, parent=None):
        super().__init__(parent)
        self.light = light
        self.cores = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_cores(self, cores):
        """cores: daoSysInfo.SysInfo.cores() dicts."""
        resize = len(cores) != len(self.cores)
        self.cores = cores
        if resize:
            self.setFixedHeight(self._height())
        self.update()

    def _cols(self):
        """The columns that fit the width (at least one)."""
        return max(1, min(len(self.cores), int(self.width() // self.COLUMN_WIDTH)))

    def _rows(self):
        return max(1, math.ceil(len(self.cores) / self._cols()))

    def _height(self):
        return self._rows() * (self.fontMetrics().height() + 3) + 4

    def sizeHint(self):
        return QSize(self.COLUMN_WIDTH * 4, self._height())

    def minimumSizeHint(self):
        return QSize(self.COLUMN_WIDTH, self._height())

    def resizeEvent(self, event):
        # the rows follow the width: the height must too
        self.setFixedHeight(self._height())
        super().resizeEvent(event)

    def paintEvent(self, event):
        if not self.cores:
            return
        p = QPainter(self)
        fm = self.fontMetrics()
        rows = self._rows()
        cols = self._cols()
        line = fm.height() + 3
        colw = self.width() / cols
        label_w = fm.horizontalAdvance("000 i ")
        value_w = fm.horizontalAdvance(" 100%")
        fg = QColor("#000000") if self.light else QColor("#cccccc")
        muted = QColor("#707070") if self.light else QColor("#8c8c8c")
        accent = QColor("#1f6feb") if self.light else QColor("#58a6ff")
        trough = QColor("#e4e4e4") if self.light else QColor("#2a2a2a")
        for i, c in enumerate(self.cores):
            x = (i // rows) * colw + 2
            y = (i % rows) * line + 2
            mark = "i" if c["isolated"] else ("n" if c["nohz"] else "")
            p.setPen(accent if c["isolated"] else fg)
            p.drawText(int(x), int(y), int(label_w), line, Qt.AlignLeft | Qt.AlignVCenter,
                       "%d %s" % (c["id"], mark))
            bar_x = x + label_w
            bar_w = max(10, colw - label_w - value_w - 10)
            p.fillRect(int(bar_x), int(y + 2), int(bar_w), line - 4, trough)
            if c["online"]:
                p.fillRect(int(bar_x), int(y + 2), int(bar_w * min(c["load"], 100) / 100), line - 4,
                           load_color(c["load"], self.light))
                text = "%3.0f%%" % c["load"]
            else:
                text = "off"
            p.setPen(fg if c["online"] else muted)
            p.drawText(int(bar_x + bar_w + 4), int(y), int(value_w), line, Qt.AlignRight | Qt.AlignVCenter, text)
        p.end()


class _Item(QTableWidgetItem):
    """A table cell that sorts by a number (its UserRole) when it has one, not by its text."""

    def __init__(self, text, key=None):
        super().__init__(text)
        self.setData(Qt.UserRole, key)

    def __lt__(self, other):
        a, b = self.data(Qt.UserRole), other.data(Qt.UserRole)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


class SysInfoPanel(QWidget):
    """The System panel: a summary line, the core bars, the threads table and the GPUs table.

    light: the light theme's colours. Reads nothing until start(); stop() when hidden.
    """

    THREAD_COLUMNS = ["PID", "TID", "process", "thread", "note", "core", "may run on", "policy",
                      "prio", "load %", "invol/s", "invol", "migrations"]
    GPU_COLUMNS = ["GPU", "name", "util %", "mem util %", "memory", "temp", "SM MHz", "mem MHz",
                   "power", "throttle"]

    def __init__(self, light=False, parent=None, interval_ms=1000):
        super().__init__(parent)
        self.light = light
        self.info = None
        why = daoSysInfo.available()
        if not why:
            try:
                self.info = daoSysInfo.SysInfo()
            except OSError as e:
                why = str(e)
        self.timer = QTimer(self)
        self.timer.setInterval(interval_ms)
        self.timer.timeout.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        # the summary and the controls
        top = QHBoxLayout()
        self.summary = QLabel(why or "")
        self.summary.setStyleSheet("font-weight: bold;")
        top.addWidget(self.summary, 1)
        top.addWidget(QLabel("threads:"))
        self.which = QComboBox()
        self.which.addItem("real-time or pinned", "pinned")
        self.which.addItem("real-time", "rt")
        self.which.addItem("all", "all")
        self.which.setToolTip("pinned: allowed on half the cores or fewer")
        self.which.currentIndexChanged.connect(self.refresh)
        top.addWidget(self.which)
        self.kernel = QCheckBox("kernel")
        self.kernel.setToolTip("the kernel's threads too (kworker, ksoftirqd, migration...)")
        self.kernel.toggled.connect(self.refresh)
        top.addWidget(self.kernel)
        self.save_button = QPushButton("save")
        self.save_button.setToolTip("save the last reading (cores, GPUs, every thread with its note) as JSON\n"
                                    "in $DAODATA (or the current directory): daoSysInfo_<host>_<time>.json")
        self.save_button.clicked.connect(self.save)
        top.addWidget(self.save_button)
        layout.addLayout(top)
        self.saved = QLabel("")
        self.saved.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.saved)
        self.saved.hide()

        self.bars = CoreBars(light)
        layout.addWidget(self.bars)

        # threads above, GPUs below, the user sets the split
        split = QSplitter(Qt.Vertical)
        self.threads = self._table(self.THREAD_COLUMNS)
        self.threads.sortItems(self.THREAD_COLUMNS.index("load %"), Qt.DescendingOrder)
        split.addWidget(self.threads)
        self.gpus = self._table(self.GPU_COLUMNS)
        self.gpus.sortItems(0, Qt.AscendingOrder)
        split.addWidget(self.gpus)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)

        if not self.info:
            self.which.setEnabled(False)
            self.kernel.setEnabled(False)
            self.save_button.setEnabled(False)

    @staticmethod
    def _table(columns):
        t = QTableWidget(0, len(columns))
        t.setHorizontalHeaderLabels(columns)
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectRows)
        t.setSortingEnabled(True)
        # Interactive, sized once per fill (_fitted): ResizeToContents would measure the whole
        # column again at each setItem, seconds for a refresh of a few hundred rows
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    @staticmethod
    def _filling(t, rows):
        """Before filling table t with rows rows: no sorting, no painting until _fitted."""
        t.setUpdatesEnabled(False)
        t.setSortingEnabled(False)  # filling a sorted table moves the rows under the cursor
        t.setRowCount(rows)

    @staticmethod
    def _fitted(t):
        """After filling: the columns fit their contents (once), sorted and painted again."""
        t.resizeColumnsToContents()
        t.setSortingEnabled(True)
        t.setUpdatesEnabled(True)

    # ------------------------------------------------------------------ reading
    def start(self):
        """Reads now, then once a second."""
        if self.info:
            self.info.update()  # the reference the first loads are computed from
            self.timer.start()
            QTimer.singleShot(300, self.refresh)

    def stop(self):
        self.timer.stop()

    def refresh(self):
        """Takes a reading and shows it."""
        if not self.info:
            return
        try:
            self.info.update()
        except OSError as e:
            self.summary.setText(str(e))
            return
        cores = self.info.cores()
        self.bars.set_cores(cores)
        which = self.which.currentData()
        kernel = self.kernel.isChecked()
        everything = self.info.threads("all", kernel=True)
        notes = findings(everything, sum(1 for c in cores if c["online"]))
        shown = self.info.threads(which, kernel=kernel)
        self._fill_threads(shown, notes)
        gpus = self.info.gpus()
        self._fill_gpus(gpus)

        text = daoSysInfo.summary(cores, len(shown), notes, len(gpus), self.info.gpu_status)
        self.summary.setText(text)

    def save(self):
        """Saves the last reading (daoSysInfo.save) and says where."""
        if not self.info:
            return
        try:
            path = daoSysInfo.save(self.info, shown=self.which.currentData())
            self.saved.setText("saved: " + path)
        except OSError as e:
            self.saved.setText("not saved: %s" % e)
        self.saved.show()

    # ------------------------------------------------------------------ tables
    def _fill_threads(self, threads, notes):
        t = self.threads
        self._filling(t, len(threads))
        red = QColor("#e5534b") if not self.light else QColor("#c0302b")
        amber = QColor("#d4a72c") if not self.light else QColor("#9a6b00")
        for row, x in enumerate(threads):
            level, note = notes.get(x["tid"], (None, ""))
            prio = x["priority"] if x["policy"] in (1, 2) else x["nice"]
            migrations = "" if x["migrations"] < 0 else str(x["migrations"])
            cells = [
                _Item(str(x["pid"]), x["pid"]),
                _Item(str(x["tid"]), x["tid"]),
                _Item(x["process"]),
                _Item(x["name"]),
                _Item(note),
                _Item(str(x["cpu"]), x["cpu"]),
                _Item(x["affinity"] + (" (isolated)" if x["isolated"] else "")),
                _Item(x["policyName"]),
                _Item(str(prio), prio),
                _Item("%.1f" % x["load"], x["load"]),
                _Item("%.1f" % x["nivcswRate"], x["nivcswRate"]),
                _Item(str(x["nivcsw"]), x["nivcsw"]),
                _Item(migrations, x["migrations"]),
            ]
            cells[self.THREAD_COLUMNS.index("prio")].setToolTip("real-time priority (FIFO, RR) or nice")
            for col, item in enumerate(cells):
                if level == "error":
                    item.setForeground(red)
                elif level == "warning":
                    item.setForeground(amber)
                t.setItem(row, col, item)
        self._fitted(t)

    def _fill_gpus(self, gpus):
        t = self.gpus
        self._filling(t, len(gpus))
        for row, g in enumerate(gpus):
            mem = "%d / %d MiB" % (g["memUsed"] >> 20, g["memTotal"] >> 20)
            power = "%.0f W" % (g["power"] / 1000) if g["power"] >= 0 else "?"
            cells = [
                _Item(str(g["index"]), g["index"]),
                _Item(g["name"]),
                _Item(_num(g["util"]), g["util"]),
                _Item(_num(g["memUtil"]), g["memUtil"]),
                _Item(mem, g["memUsed"]),
                _Item("%d °C" % g["temperature"] if g["temperature"] >= 0 else "?", g["temperature"]),
                _Item(_num(g["smClock"]), g["smClock"]),
                _Item(_num(g["memClock"]), g["memClock"]),
                _Item(power, g["power"]),
                _Item(", ".join(g["throttleReasons"]) or "none"),
            ]
            for col, item in enumerate(cells):
                t.setItem(row, col, item)
        self._fitted(t)
        t.setVisible(bool(gpus))
        # as tall as its rows: the threads get the rest
        height = t.horizontalHeader().height() + 2 * t.frameWidth() + 2
        for row in range(t.rowCount()):
            height += t.rowHeight(row)
        t.setMaximumHeight(height)
        t.setMinimumHeight(height)


def _num(v):
    """A value NVML gives (-1: unknown)."""
    return "?" if v < 0 else "%.0f" % v


if __name__ == "__main__":
    import sys
    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv)
    w = SysInfoPanel(light="--light" in sys.argv)
    w.setWindowTitle("DAO system")
    w.resize(1100, 700)
    w.show()
    w.start()
    sys.exit(app.exec_())
