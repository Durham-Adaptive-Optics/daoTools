#!/usr/bin/env python3
"""
daoShmViewer.py: the DAO shared memories of /tmp, live, with the DAQ, snapshots, tmux,
SHM-to-SHM latency, semaphores and system tabs (PyQt).

    daoShmViewer.py [--light]

The list shows each SHM's shape, type and update rate, read from its header every second
(dao.shm_info: nothing opened); the SHM clicked is opened (dao.shm) and shown, its frames
read when its counter changes (10 times a second at most). Writes (Set Data, table edits,
Create SHM, loads) go through libdao.

examples:
  daoShmViewer.py                 # dark theme
  daoShmViewer.py --light         # light theme
  daoShmViewer -py                # the same through the daoShmViewer launcher
"""

################################################
#                  IMPORTS
################################################

import argparse
import gc
import os
import signal
import subprocess
import sys

import dao
import time
import yaml
import magicplot
import numpy as np
import pyqtgraph as pg
from daoDAQClient import DAQState, DAQClient
try:
    from daoSysInfoWidgets import SysInfoPanel   # the System tab (libdaoSysInfo)
except ImportError as e:                         # an older install: no System tab
    SysInfoPanel = None
    SYSINFO_MISSING = str(e)
from astropy.io import fits
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PyQt5.QtCore import QAbstractTableModel, QDir, Qt, QTimer
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QAction, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem,
    QMainWindow, QMessageBox, QPushButton, QRadioButton, QSpinBox,
    QStackedWidget, QStatusBar, QSplitter, QTabWidget, QTableView,
    QAbstractItemView, QTextEdit, QToolBar, QVBoxLayout, QWidget,
    QTreeWidget, QTreeWidgetItem, QScrollArea, QFrame
)

def process_command(pid):
    """The command line of process pid (Linux), or ''."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""

def short_command(cmd):
    """The program of a command line: the script of 'python script.py', else the executable."""
    parts = cmd.split()
    if not parts:
        return "?"
    exe = os.path.basename(parts[0])
    if exe.startswith("python") and len(parts) > 1:
        if parts[1] == "-c":
            return exe + " -c"
        if parts[1] == "-m" and len(parts) > 2:
            return parts[2]
        args = [a for a in parts[1:] if not a.startswith("-")]
        if args:
            return os.path.basename(args[0])
    return exe

################################################
#               Theme
################################################

# --light, set by main() (which takes it out of sys.argv before Qt sees the arguments)
LIGHT = False

def make_stylesheet(light):
    """Same dark-by-default convention as the rest of gui/ (daoDmCtrl.py,
    daoLoopDisp.py, ...), extended to the wider widget set this viewer uses
    (tabs, lists, tables, combo boxes, text edit, tool/status bars)."""
    if light:
        return """
            QMainWindow, QWidget { background-color: #f0f0f0; color: #000000; }
            QLabel, QCheckBox, QRadioButton { color: #000000; }
            QPushButton {
                background-color: #e0e0e0; color: #000000;
                border: 1px solid #aaa; padding: 4px 8px; border-radius: 3px;
            }
            QPushButton:hover   { background-color: #d0d0d0; }
            QPushButton:pressed { background-color: #bbb; }
            QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget,
            QTableView, QTreeWidget {
                background-color: #ffffff; color: #000000; border: 1px solid #aaa;
            }
            QGroupBox {
                border: 1px solid #aaa; border-radius: 4px;
                margin-top: 8px; color: #000000;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 8px; color: #555555; }
            QTabWidget::pane { border: 1px solid #aaa; }
            QTabBar::tab {
                background: #e0e0e0; color: #000000;
                border: 1px solid #aaa; padding: 4px 10px;
            }
            QTabBar::tab:selected { background: #ffffff; }
            QToolBar, QStatusBar { background-color: #e8e8e8; color: #000000; }
            QHeaderView::section { background-color: #e0e0e0; color: #000000; border: 1px solid #aaa; }
        """
    else:
        return """
            QMainWindow, QWidget { background-color: #1e1e1e; color: #cccccc; }
            QLabel, QCheckBox, QRadioButton { color: #cccccc; }
            QPushButton {
                background-color: #3a3a3a; color: #cccccc;
                border: 1px solid #555555; padding: 4px 8px; border-radius: 3px;
            }
            QPushButton:hover   { background-color: #4a4a4a; }
            QPushButton:pressed { background-color: #555555; }
            QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget,
            QTableView, QTreeWidget {
                background-color: #2a2a2a; color: #cccccc; border: 1px solid #555555;
            }
            QGroupBox {
                border: 1px solid #555555; border-radius: 4px;
                margin-top: 8px; color: #cccccc;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 8px; color: #aaaaaa; }
            QTabWidget::pane { border: 1px solid #555555; }
            QTabBar::tab {
                background: #2a2a2a; color: #cccccc;
                border: 1px solid #555555; padding: 4px 10px;
            }
            QTabBar::tab:selected { background: #3a3a3a; }
            QToolBar, QStatusBar { background-color: #262626; color: #cccccc; }
            QHeaderView::section { background-color: #3a3a3a; color: #cccccc; border: 1px solid #555555; }
        """


################################################
#               Custom Widgets
################################################

class DaqSessionConfig(QWidget):
    ''' PyQt5 widget for configuring a DAQ session '''
    
    def __init__(self): 
        super().__init__()
        self.createUI()
    
    def createUI(self):
        groupBox = QGroupBox("Required Parameters")
        layout = QFormLayout()
        
        defaultRootStorage = os.getenv("DAODATA", "")
        self.pathDisplay = QLineEdit(defaultRootStorage)
        self.pathDisplay.setReadOnly(True)
        
        selectBtn = QPushButton("Pick")
        selectBtn.clicked.connect(self.selectDirectory)
        
        inputLayout = QHBoxLayout()
        inputLayout.addWidget(self.pathDisplay)
        inputLayout.addWidget(selectBtn)
        
        layout.addRow("Root Storage:", inputLayout)
        
        groupBox.setLayout(layout)
        
        mainLayout = QVBoxLayout()
        mainLayout.addWidget(groupBox)
        self.setLayout(mainLayout)

    def selectDirectory(self):
        path = QFileDialog.getExistingDirectory(self, "Select Directory")
        if path:
            self.pathDisplay.setText(path)
            
class FileDaqConfig(QWidget):
    ''' PyQt5 widget for configuring a DAQ file resource '''
    
    def __init__(self, sourcePath: str): 
        super().__init__()
        self.source = sourcePath
        self.createUI()
    
    def createUI(self):
        groupBox = QGroupBox("Required Parameters")
        layout = QFormLayout()
        
        self.pathDisplay = QLineEdit(self.source)
        self.pathDisplay.setReadOnly(True)
        layout.addRow("File Path", self.pathDisplay)

        groupBox.setLayout(layout)
        mainLayout = QVBoxLayout()
        mainLayout.addWidget(groupBox)
        self.setLayout(mainLayout)


class SmemDaqConfig(QWidget):
    ''' PyQt5 widget for configuring a DAQ smem resource '''
    NUMERIC_MAX_SENTINEL: int = 999999999
    
    def __init__(self, sourcePath: str): 
        super().__init__()
        self.source = sourcePath
        self.createUI()
        
    def createUI(self):
        mainLayout = QVBoxLayout()
        
        requiredGroup = QGroupBox("Required Parameters")
        requiredLayout = QFormLayout()
        
        self.pathDisplay = QLineEdit(self.source)
        self.pathDisplay.setReadOnly(True)
        requiredLayout.addRow("Shared Memory Path:", self.pathDisplay)
        
        requiredGroup.setLayout(requiredLayout)
        
        optionalGroup = QGroupBox("Optional Parameters")
        optionalLayout = QFormLayout()
        
        self.formatInput = QComboBox()
        self.formatInput.addItems(["fits"])
        self.formatInput.setCurrentIndex(0)
        optionalLayout.addRow("Export As:", self.formatInput)
        
        self.samplesInput = QSpinBox()
        self.samplesInput.setMinimum(-1)
        self.samplesInput.setMaximum(self.NUMERIC_MAX_SENTINEL)
        self.samplesInput.setValue(-1)
        optionalLayout.addRow("Sample Limit:", self.samplesInput)
        
        self.fileRolloverInput = QSpinBox()
        self.fileRolloverInput.setMinimum(-1)
        self.fileRolloverInput.setMaximum(self.NUMERIC_MAX_SENTINEL)
        self.fileRolloverInput.setValue(-1)
        optionalLayout.addRow("File Rollover:", self.fileRolloverInput)
        
        self.daqAffinityInput = QSpinBox()
        self.daqAffinityInput.setMinimum(-1)
        self.daqAffinityInput.setMaximum(self.NUMERIC_MAX_SENTINEL)
        self.daqAffinityInput.setValue(-1)
        optionalLayout.addRow("DAQ Affinity:", self.daqAffinityInput)
        
        self.sinkAffinityInput = QSpinBox()
        self.sinkAffinityInput.setMinimum(-1)
        self.sinkAffinityInput.setMaximum(self.NUMERIC_MAX_SENTINEL)
        self.sinkAffinityInput.setValue(-1)
        optionalLayout.addRow("Sink Affinity:", self.sinkAffinityInput)
        
        self.bufferLimitInput = QSpinBox()
        self.bufferLimitInput.setMinimum(-1)
        self.bufferLimitInput.setMaximum(self.NUMERIC_MAX_SENTINEL)
        self.bufferLimitInput.setValue(-1)
        optionalLayout.addRow("Buffer Limit:", self.bufferLimitInput)
        
        checkboxLayout = QHBoxLayout()
        self.metadataOnlyInput = QCheckBox("Metadata Only")
        self.metadataOnlyInput.setChecked(False)
        self.eagerStartInput = QCheckBox("Eager Start")
        self.eagerStartInput.setChecked(True)
        checkboxLayout.addWidget(self.metadataOnlyInput)
        checkboxLayout.addWidget(self.eagerStartInput)
        checkboxLayout.addStretch()
        optionalLayout.addRow("", checkboxLayout)
        
        optionalGroup.setLayout(optionalLayout)
        
        mainLayout.addWidget(requiredGroup)
        mainLayout.addWidget(optionalGroup)
        mainLayout.addStretch()
        
        self.setLayout(mainLayout)
            
class NumpyTableModel(QAbstractTableModel):
    """Model for displaying and editing NumPy arrays in table view."""
    def __init__(self, data, shm, parent=None):
        super().__init__(parent)
        self._data = data
        self._shm = shm

    def rowCount(self, parent=None):
        return self._data.shape[0]

    def columnCount(self, parent=None):
        return self._data.shape[1]

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DisplayRole:
            value = self._data[index.row(), index.column()]
            return f"{value:.3f}"
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role == Qt.EditRole:
            try:
                self._data[index.row(), index.column()] = float(value)
                self.dataChanged.emit(index, index, [Qt.DisplayRole])
                self._shm.set_data(self._data)
                return True
            except ValueError:
                return False
        return False

    def flags(self, index):
        return Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable

class GraphWidget(QWidget):
    """Widget for displaying graph visualizations."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.figure = Figure()
        self.canvas = FigureCanvas(self.figure)
        layout = QVBoxLayout(self)
        layout.addWidget(self.canvas)
        self.setLayout(layout)
        self.plot()

    def plot(self, data=None):
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        if data is not None:
            if data.ndim == 1:
                ax.plot(data)
            else:
                ax.imshow(data)
        else:
            ax.plot([0, 1, 2, 3], [10, 1, 20, 3])
        self.canvas.draw()

class CreateShmDialog(QDialog):
    """Dialog for creating shared memory arrays."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Create Shared Memory")
        layout = QGridLayout(self)
        
        # Name input
        layout.addWidget(QLabel("Name:"), 0, 0)
        self.nameEdit = QLineEdit()
        self.nameEdit.setPlaceholderText("Enter shm name")
        layout.addWidget(self.nameEdit, 0, 1)
        
        # Shape input
        layout.addWidget(QLabel("Shape:"), 1, 0)
        self.shapeEdit = QLineEdit()
        self.shapeEdit.setPlaceholderText("Enter shape as comma-separated values (e.g., 128,128,3)")
        layout.addWidget(self.shapeEdit, 1, 1)
        
        # Data type input
        layout.addWidget(QLabel("Data Type:"), 2, 0)
        self.dtypeComboBox = QComboBox()
        self.dtypeComboBox.addItems([
            "int8", "int16", "int32", "int64",
            "uint8", "uint16", "uint32", "uint64",
            "float32", "float64", "complex64", "complex128"
        ])
        layout.addWidget(self.dtypeComboBox, 2, 1)
        
        # Buttons
        buttonBox = QHBoxLayout()
        self.createButton = QPushButton("Create")
        self.createButton.clicked.connect(self.accept)
        self.cancelButton = QPushButton("Cancel")
        self.cancelButton.clicked.connect(self.reject)
        
        buttonBox.addWidget(self.createButton)
        buttonBox.addWidget(self.cancelButton)
        layout.addLayout(buttonBox, 3, 0, 1, 2)
        
        self.setLayout(layout)
    
    def get_values(self):
        return {
            "name": self.nameEdit.text(),
            "shape": self.shapeEdit.text(),
            "dtype": self.dtypeComboBox.currentText()
        }

class SetDataDialog(QDialog):
    """Dialog for setting shared memory data values."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Set Data")
        self.resize(350, 200)
        
        layout = QVBoxLayout(self)
        
        # Option group
        self.optionGroup = QButtonGroup(self)
        
        # Option 1: Set all to value
        self.setValueRadio = QRadioButton("Set all data to value:")
        self.optionGroup.addButton(self.setValueRadio)
        self.setValueRadio.setChecked(True)  # Default option
        
        valueLayout = QHBoxLayout()
        self.valueEdit = QDoubleSpinBox()
        self.valueEdit.setRange(-1e9, 1e9)
        self.valueEdit.setValue(0)
        self.valueEdit.setDecimals(3)
        valueLayout.addWidget(self.setValueRadio)
        valueLayout.addWidget(self.valueEdit)
        
        # Option 2: Randomize
        self.randomizeRadio = QRadioButton("Randomize data between:")
        self.optionGroup.addButton(self.randomizeRadio)
        
        randomLayout = QHBoxLayout()
        self.minEdit = QDoubleSpinBox()
        self.minEdit.setRange(-1e9, 1e9)
        self.minEdit.setValue(0)
        self.minEdit.setDecimals(3)
        
        self.maxEdit = QDoubleSpinBox()
        self.maxEdit.setRange(-1e9, 1e9)
        self.maxEdit.setValue(1)
        self.maxEdit.setDecimals(3)
        
        randomLayout.addWidget(self.randomizeRadio)
        randomLayout.addWidget(QLabel("Min:"))
        randomLayout.addWidget(self.minEdit)
        randomLayout.addWidget(QLabel("Max:"))
        randomLayout.addWidget(self.maxEdit)
        
        # Add layouts to main layout
        layout.addLayout(valueLayout)
        layout.addLayout(randomLayout)
        
        # Add buttons
        buttonBox = QHBoxLayout()
        self.applyButton = QPushButton("Apply")
        self.applyButton.clicked.connect(self.accept)
        self.cancelButton = QPushButton("Cancel")
        self.cancelButton.clicked.connect(self.reject)
        
        buttonBox.addWidget(self.applyButton)
        buttonBox.addWidget(self.cancelButton)
        
        layout.addStretch()
        layout.addLayout(buttonBox)
        
    def get_values(self):
        """Get the selected option and values."""
        if self.setValueRadio.isChecked():
            return {
                "mode": "set_value",
                "value": self.valueEdit.value()
            }
        else:
            return {
                "mode": "randomize",
                "min": self.minEdit.value(),
                "max": self.maxEdit.value()
            }

################################################
#           daoShmViewer UI
################################################

SHM_INFO_ROLE = Qt.UserRole + 1          # (shape, type, rate, GPU) of an SHM list item


class ShmListDelegate(QStyledItemDelegate):
    """An SHM list row: the name on the left (elided), then aligned columns on the right:
    shape, type, rate, GPU (as the Rust viewers' lists)."""

    @staticmethod
    def widths(fm):
        return (fm.horizontalAdvance("9999x9999"), fm.horizontalAdvance("complex128"),
                fm.horizontalAdvance("99999 Hz"), fm.horizontalAdvance(" GPU"))

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        name, opt.text = opt.text, ""
        widget = opt.widget
        style = widget.style() if widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, widget)
        selected = bool(opt.state & QStyle.State_Selected)
        text = opt.palette.highlightedText().color() if selected else opt.palette.text().color()
        muted = opt.palette.placeholderText().color() if not selected else text
        rect = opt.rect.adjusted(4, 0, -4, 0)
        painter.save()
        painter.setFont(opt.font)
        cols = index.data(SHM_INFO_ROLE)
        right = rect.right()
        if cols:
            ws = self.widths(opt.fontMetrics)
            aligns = (Qt.AlignRight, Qt.AlignLeft, Qt.AlignRight, Qt.AlignRight)
            x = right
            painter.setPen(muted)
            for value, w, align in reversed(list(zip(cols, ws, aligns))):
                x -= w
                cell = rect.adjusted(x - rect.left(), 0, 0, 0)
                cell.setWidth(w)
                painter.drawText(cell, align | Qt.AlignVCenter, value)
                x -= 6
            right = x
        painter.setPen(text)
        nameRect = rect.adjusted(0, 0, right - rect.right(), 0)
        painter.drawText(nameRect, Qt.AlignLeft | Qt.AlignVCenter,
                         opt.fontMetrics.elidedText(name, Qt.ElideRight, max(0, nameRect.width())))
        painter.restore()


class daoShmViewer(QMainWindow):
    """Main application window for the DAO Shared Memory Viewer."""
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DAO Shared Memory Viewer")
        self.init_variables()
        self.init_ui()
        self.setup_timers()
        self.setup_connections()
        self.slice_selector = None  # Add slice selector variable
        self.slice_widget = None  # Add slice widget container variable
        self.resize(1024, 768)

    def init_variables(self):
        """Initialize class variables."""
        self.shm = None
        self.lastCounter = 0
        self.FLAT = False
        self.TABLE = False
        self.ShowTable = False
        self.dataCounter = 0
        self.stillRunning = False
        self.current_slice = 0
        self.is_3d = False
        self.rotation_angle = 270  # Rotation angle: 0, 90, 180, or 270
        self.BAR = False  # Show 1D data as a bar plot instead of a line plot
        self.barItem = None
        
        # Directory to monitor
        self.dir = QDir("/tmp")
        self.filters = ["*.im.shm"]

    def init_ui(self):
        """Initialize the user interface."""
        # Central widget and main layout
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        
        # Create status bar
        self.statusBar = QStatusBar()
        self.setStatusBar(self.statusBar)
        
        # Create toolbar
        self.setup_toolbar()
        
        # Top splitter: File list and visualization
        self.top_splitter = QSplitter(Qt.Horizontal)
        
        # Left side: File table
        self.setup_file_table()
        self.top_splitter.addWidget(self.file_browser_widget)
        
        # Right side: Graph/visualization
        self.graphWidget = magicplot.MagicPlot()
        self.top_splitter.addWidget(self.graphWidget)
        
        # Main splitter: Top layout and controls
        self.main_splitter = QSplitter(Qt.Vertical)
        self.main_splitter.addWidget(self.top_splitter)
        
        # Bottom: Tabbed controls
        self.setup_tab_widget()
        self.main_splitter.addWidget(self.tabWidget)
        
        # Set splitter proportions
        self.main_splitter.setSizes([300, 500])  # Adjusted proportions
        self.top_splitter.setSizes([300, 700])
        
        main_layout.addWidget(self.main_splitter)

    def setup_toolbar(self):
        """Setup the application toolbar."""
        toolbar = QToolBar("Main Toolbar")
        self.addToolBar(toolbar)
        
        # Refresh action
        refresh_action = QAction("Refresh", self)
        refresh_action.triggered.connect(self.updateFileList)
        toolbar.addAction(refresh_action)
        
        # Create SHM action
        create_shm_action = QAction("Create SHM", self)
        create_shm_action.triggered.connect(self.show_create_shm_dialog)
        toolbar.addAction(create_shm_action)
        
        # Toggle view action
        toggle_view_action = QAction("Toggle View", self)
        toggle_view_action.triggered.connect(self.toggle_view)
        toolbar.addAction(toggle_view_action)
        
        # Set data action
        set_data_action = QAction("Set Data", self)
        set_data_action.triggered.connect(self.showSetDataDialog)
        toolbar.addAction(set_data_action)
        
        # Rotate action
        self.rotate_action = QAction(f"Rotate ({self.rotation_angle}°)", self)
        self.rotate_action.triggered.connect(self.rotate_image)
        toolbar.addAction(self.rotate_action)

        # Bar plot toggle (for 1D data)
        self.bar_plot_action = QAction("Bar Plot", self)
        self.bar_plot_action.setCheckable(True)
        self.bar_plot_action.setChecked(self.BAR)
        self.bar_plot_action.setEnabled(False)
        self.bar_plot_action.triggered.connect(self.toggle_bar_plot)
        toolbar.addAction(self.bar_plot_action)

    def setup_file_table(self):
        """Setup the file table widget."""
        # Create a container widget for the file browser section
        file_browser_widget = QWidget()
        file_browser_layout = QVBoxLayout(file_browser_widget)
        file_browser_layout.setContentsMargins(0, 0, 0, 0)
        
        # Add search filter
        self.search_filter = QLineEdit()
        self.search_filter.setPlaceholderText("Search files...")
        self.search_filter.textChanged.connect(self.filter_files)
        file_browser_layout.addWidget(self.search_filter)
        
        self.file_list_widget = QListWidget(self)
        self.file_list_widget.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # name, then shape, type, rate and GPU columns (ShmListDelegate), a little smaller
        listFont = self.file_list_widget.font()
        listFont.setPointSizeF(max(7.0, listFont.pointSizeF() - 1))
        self.file_list_widget.setFont(listFont)
        self.file_list_widget.setItemDelegate(ShmListDelegate(self.file_list_widget))
        self._listWidthSet = False
        
        # Add keyboard navigation support
        self.file_list_widget.keyPressEvent = self.shmListKeyPressEvent
        
        # Add table to layout
        file_browser_layout.addWidget(self.file_list_widget)
        
        # Store reference to the container widget
        self.file_browser_widget = file_browser_widget
        
        # Initial file listing; then the shape, type and rate of each SHM, read from its
        # header every second (dao.shm_info: no SHM opened)
        self._listCounts = {}
        self.updateFileList()
        self.listInfoTimer = QTimer(self)
        self.listInfoTimer.timeout.connect(self.refreshListInfo)
        self.listInfoTimer.start(1000)

    def shmListKeyPressEvent(self, event):
        """Handle key press events in the tableWidget for navigation.
        
        This allows up/down arrows to change the selected row and automatically
        trigger the same behavior as if the cell was clicked.
        """
        # Get the current row
        currentRow = self.file_list_widget.currentRow()
        
        # Handle Up/Down arrow keys
        if event.key() == Qt.Key_Up and currentRow > 0:
            # Move to the row above
            newRow = currentRow - 1
            self.file_list_widget.setCurrentRow(newRow)
            self.onShmClicked(self.file_list_widget.item(newRow))
        elif event.key() == Qt.Key_Down and currentRow < self.file_list_widget.count() - 1:
            # Move to the row below
            newRow = currentRow + 1
            self.file_list_widget.setCurrentRow(newRow)
            self.onShmClicked(self.file_list_widget.item(newRow))
        else:
            # For all other keys, use the default event handler
            super(self.file_list_widget.__class__, self.file_list_widget).keyPressEvent(event)

    def setup_tab_widget(self):
        """Setup the tabbed control panel."""
        self.tabWidget = QTabWidget()
        self.tabWidget.setMinimumSize(400, 300)  # Increased minimum height from 200 to 300
        self.tabWidget.setTabsClosable(True)
        self.tabWidget.setMovable(True)
        self.tabWidget.setTabsClosable(False)
        
        # Tab 1: File Metadata
        self.setup_metadata_tab()
        
        # Tab 2: Recording controls
        self.setup_daq_tab()
        
        # Tab 3: Load
        self.setup_load_tab()
        
        # Tab 4: Snapshot
        self.setup_snapshot_tab()
        
        # Tab 5: Tmux Sessions
        self.setup_tmux_tab()

        # Tab 6: SHM Latency
        self.setup_latency_tab()

        # Tab 7: Semaphores
        self.setup_semaphore_tab()

        # Tab 8: System (cores, threads, GPUs)
        self.setup_system_tab()

    def setup_system_tab(self):
        """The System tab: the cores' loads, the real-time and pinned threads (preempted or
        sharing a core shown in red / amber) and the GPUs, read once a second while shown
        (daoSysInfoWidgets.SysInfoPanel, libdaoSysInfo)."""
        if SysInfoPanel is None:
            self.sysTab = QLabel("System tab unavailable: " + SYSINFO_MISSING)
            self.sysTab.setAlignment(Qt.AlignCenter)
        else:
            self.sysTab = SysInfoPanel(light=LIGHT)
        self.tabWidget.addTab(self.sysTab, "System")

    def setup_daq_tab(self):
        """Setup the recording tab."""
        
        self.daqTimer = QTimer()
        self.daqTimer.timeout.connect(self.daqSync)
        self.daqTimer.setInterval(1000)                    # 1 s: a DAQ session lasts minutes
        
        self.daqSourceNames = []
        self.daqWidgetArea = QStackedWidget()
        self.daqView = QTreeWidget()
        self.daqView.header().hide()
        self.daqView.itemClicked.connect(self.displayDaqConfig)
        self.initDaqConfig()
        
        # create (bottom) action buttons
        buttonLayout = QHBoxLayout()

        self.addDaqSrcBtn = QPushButton("Add File")
        self.addDaqSrcBtn.clicked.connect(self.daqAddBtnCallback)
        buttonLayout.addWidget(self.addDaqSrcBtn)

        delDaqSrcBtn = QPushButton("Delete")
        delDaqSrcBtn.clicked.connect(self.deleteDaqSrc)
        buttonLayout.addWidget(delDaqSrcBtn)

        clearDaqSrcsBtn = QPushButton("Clear")
        clearDaqSrcsBtn.clicked.connect(self.initDaqConfig)
        buttonLayout.addWidget(clearDaqSrcsBtn)
        
        importBtn = QPushButton("Import")
        importBtn.clicked.connect(self.importDaqConfig)
        buttonLayout.addWidget(importBtn)

        exportBtn = QPushButton("Export")
        exportBtn.clicked.connect(self.exportDaqConfigToFile)
        buttonLayout.addWidget(exportBtn)
        
        self.daqBtn = QPushButton("Start DAQ")
        self.daqBtn.clicked.connect(self.startDaq)
        buttonLayout.addWidget(self.daqBtn)

        # assemble widgets into a new tab
        hLayout = QHBoxLayout()
        hLayout.addWidget(self.daqView, 1)
        hLayout.addWidget(self.daqWidgetArea, 3)
        
        layout = QVBoxLayout()
        layout.addLayout(hLayout)
        layout.addLayout(buttonLayout)
        
        widget = QWidget()
        widget.setLayout(layout)
        self.tabWidget.addTab(widget, "DAQ")
        
    def setup_metadata_tab(self):
        """Setup the metadata tab."""
        def open_file_dialog():
            filePath, _ = QFileDialog.getSaveFileName(self, "Select Output File", os.getenv("DAODATA", os.getcwd()))
            if filePath:
                self.quickRecPathInput.setText(filePath)
            
        metadataTab = QWidget()
        metadataLayout = QVBoxLayout()

        quickRecLayout = QHBoxLayout()
        
        self.quickRecSampleInput = QSpinBox()
        self.quickRecSampleInput.setMinimum(1)
        self.quickRecSampleInput.setValue(1)
        self.quickRecSampleInput.setMaximum(999999)
        self.quickRecSampleInput.hide()
        
        self.quickRecPathInput = QLineEdit()
        self.quickRecPathInput.setReadOnly(True)
        self.quickRecPathInput.setPlaceholderText("Click me to select output path...")
        self.quickRecPathInput.mousePressEvent = lambda event: open_file_dialog()
        self.quickRecPathInput.hide()
        
        self.quickRecordButton = QPushButton("Quick Record")
        self.quickRecordButton.clicked.connect(lambda: self.record_file(self.quickRecPathInput.text(), self.quickRecSampleInput.value()))
        self.quickRecordButton.hide()
        
        quickRecLayout.addWidget(self.quickRecSampleInput)
        quickRecLayout.addWidget(self.quickRecPathInput)
        quickRecLayout.addWidget(self.quickRecordButton)
        
        self.metadataText = QTextEdit()
        self.metadataText.setReadOnly(True)
        
        metadataLayout.addWidget(self.metadataText)
        metadataLayout.addLayout(quickRecLayout)
        metadataLayout.addStretch()
        metadataTab.setLayout(metadataLayout)
        self.tabWidget.addTab(metadataTab, "Metadata")

    def setup_load_tab(self):
        """Setup the load tab."""
        loadTab = QWidget()
        loadForm = QFormLayout()
        
        self.loadFilenameEdit = QLineEdit()
        self.loadFilenameEdit.setReadOnly(True)
        self.loadFilenameEdit.mousePressEvent = self.openLoadFileDialog
        
        self.loadButton = QPushButton("Load")
        self.zeroButton = QPushButton("Zero")
        
        loadForm.addRow("Filename", self.loadFilenameEdit)
        loadForm.addWidget(self.loadButton)
        
        loadTab.setLayout(loadForm)
        self.tabWidget.addTab(loadTab, "Load")

    def setup_snapshot_tab(self):
        """Setup the snapshot tab."""
        snapShotTab = QWidget()
        snapShotForm = QFormLayout()
        
        self.snapshot_FilenameEdit = QLineEdit()
        self.snapshot_FilenameEdit.setReadOnly(True)
        self.snapshot_FilenameEdit.mousePressEvent = self.openLoadSnapshotDialog
        
        btnLayout = QHBoxLayout()
        self.snapshot_SaveButton = QPushButton("Save Snapshot")
        self.snapshot_LoadButton = QPushButton("Load Snapshot")
        btnLayout.addWidget(self.snapshot_LoadButton)
        btnLayout.addWidget(self.snapshot_SaveButton)

        snapShotForm.addRow("Filename", self.snapshot_FilenameEdit)
        snapShotForm.addRow(btnLayout)
        
        snapShotTab.setLayout(snapShotForm)
        self.tabWidget.addTab(snapShotTab, "Snapshot")

    def setup_tmux_tab(self):
        """Setup the tmux sessions tab."""
        tmuxTab = QWidget()
        tmuxLayout = QVBoxLayout()
        
        self.tmuxSessionList = QListWidget()
        self.tmuxConnectButton = QPushButton("Connect to Session")
        self.tmuxConnectButton.clicked.connect(self.connect_to_tmux_session)
        
        tmuxLayout.addWidget(self.tmuxSessionList)
        tmuxLayout.addWidget(self.tmuxConnectButton)
        
        tmuxTab.setLayout(tmuxLayout)
        self.tabWidget.addTab(tmuxTab, "Tmux Sessions")

    def setup_latency_tab(self):
        """Setup the SHM-to-SHM latency tab: pick two SHMs from the file list
        on the left, Start launches the real `daoTimeDiff` binary (the one
        merged with daoTimeDiffStat - see apps/timing/daoTimeDiff.c) inside its own,
        identifiable tmux session, and this tab just monitors the measurement/
        Avg/Rms SHMs it publishes. All the actual measurement math lives in
        that one C tool, not duplicated here."""
        latencyTab = QWidget()
        layout = QVBoxLayout()

        form = QFormLayout()
        self.latencyShm1Edit = QLineEdit()
        self.latencyShm1Edit.setReadOnly(True)
        self.latencyShm1Edit.setPlaceholderText("Select a SHM in the list, then click Set")
        self.latencyShm2Edit = QLineEdit()
        self.latencyShm2Edit.setReadOnly(True)
        self.latencyShm2Edit.setPlaceholderText("Select a SHM in the list, then click Set")

        self.latencySetShm1Button = QPushButton("Set from selection")
        self.latencySetShm1Button.clicked.connect(lambda: self.set_latency_shm_from_selection(1))
        self.latencySetShm2Button = QPushButton("Set from selection")
        self.latencySetShm2Button.clicked.connect(lambda: self.set_latency_shm_from_selection(2))

        shm1Row = QHBoxLayout()
        shm1Row.addWidget(self.latencyShm1Edit)
        shm1Row.addWidget(self.latencySetShm1Button)
        shm2Row = QHBoxLayout()
        shm2Row.addWidget(self.latencyShm2Edit)
        shm2Row.addWidget(self.latencySetShm2Button)
        form.addRow("SHM 1 (start)", shm1Row)
        form.addRow("SHM 2 (end)", shm2Row)

        # daoTimeDiff -S <shm1> <shm2> <measurement> -n <popSize>: it waits on a
        # semaphore of its own, so it never takes frames from the pipeline's readers
        semRow = QHBoxLayout()
        self.latencyPopSizeSpin = QSpinBox()
        self.latencyPopSizeSpin.setRange(2, 100000)
        self.latencyPopSizeSpin.setValue(100)
        semRow.addWidget(QLabel("window (-n)"))
        semRow.addWidget(self.latencyPopSizeSpin)
        semRow.addStretch()
        form.addRow("daoTimeDiff args", semRow)

        btnLayout = QHBoxLayout()
        self.latencyStartButton = QPushButton("Start")
        self.latencyStartButton.clicked.connect(self.start_latency_measurement)
        self.latencyStopButton = QPushButton("Stop")
        self.latencyStopButton.clicked.connect(self.stop_latency_measurement)
        self.latencyStopButton.setEnabled(False)
        btnLayout.addWidget(self.latencyStartButton)
        btnLayout.addWidget(self.latencyStopButton)

        self.latencySessionLabel = QLabel("tmux session: --")
        self.latencyStatsLabel = QLabel("AVG: --   RMS: --   n: 0")

        # Small and light on purpose: no autoscale fighting, no toolbar
        # buttons, capped history - these live inside a tab, not a dedicated
        # plot window. Two views of the same rolling buffer (raw samples
        # read straight from daoTimeDiff's measurement SHM, nothing
        # recomputed): a scatter trend with AVG/RMS overlaid, and a
        # histogram of its distribution.
        self.latencyPlot = pg.PlotWidget()
        self.latencyPlot.setMaximumHeight(130)
        self.latencyPlot.setBackground(None)
        self.latencyPlot.showGrid(x=False, y=True, alpha=0.15)
        self.latencyPlot.setLabel('left', 'latency (us)')
        self.latencyPlot.getPlotItem().hideButtons()
        self.latencyPlot.getPlotItem().setMenuEnabled(False)
        self.latencyCurve = self.latencyPlot.plot(
            pen=None, symbol='o', symbolSize=4, symbolPen=None, symbolBrush='#4a9eff')
        self.latencyAvgLine = pg.InfiniteLine(angle=0, pen=pg.mkPen('#55dd55', width=1))
        self.latencyAvgPlusLine = pg.InfiniteLine(angle=0, pen=pg.mkPen('#55dd55', width=1, style=Qt.DashLine))
        self.latencyAvgMinusLine = pg.InfiniteLine(angle=0, pen=pg.mkPen('#55dd55', width=1, style=Qt.DashLine))
        for ln in (self.latencyAvgLine, self.latencyAvgPlusLine, self.latencyAvgMinusLine):
            ln.hide()
            self.latencyPlot.addItem(ln)

        self.latencyHistPlot = pg.PlotWidget()
        self.latencyHistPlot.setMaximumHeight(130)
        self.latencyHistPlot.setBackground(None)
        self.latencyHistPlot.showGrid(x=False, y=True, alpha=0.15)
        self.latencyHistPlot.setLabel('left', 'count')
        self.latencyHistPlot.setLabel('bottom', 'latency (us)')
        self.latencyHistPlot.getPlotItem().hideButtons()
        self.latencyHistPlot.getPlotItem().setMenuEnabled(False)
        self.latencyHistCurve = self.latencyHistPlot.plot(
            stepMode="center", fillLevel=0, brush='#4a9eff80', pen=pg.mkPen('#4a9eff', width=1))

        plotsLayout = QHBoxLayout()
        plotsLayout.addWidget(self.latencyPlot)
        plotsLayout.addWidget(self.latencyHistPlot)

        layout.addLayout(form)
        layout.addLayout(btnLayout)
        layout.addWidget(self.latencySessionLabel)
        layout.addWidget(self.latencyStatsLabel)
        layout.addLayout(plotsLayout)
        layout.addStretch()
        latencyTab.setLayout(layout)
        self.tabWidget.addTab(latencyTab, "SHM Latency")

        self.latencyTmuxSession = None
        self.latencyMeasShm = self.latencyAvgShm = self.latencyRmsShm = self.latencyArrayShm = None
        self.latencyMeasShmName = self.latencyAvgShmName = self.latencyRmsShmName = self.latencyArrayShmName = None
        self.latencyLastCounter = None
        self.latencyTimer = QTimer(self)
        self.latencyTimer.setInterval(100)  # 10 Hz poll - plenty for a GUI readout
        self.latencyTimer.timeout.connect(self.update_latency_measurement)

    def set_latency_shm_from_selection(self, which):
        """Assign SHM 1 or SHM 2 (which=1 or 2) from whatever is currently
        selected in the main SHM list on the left - same file list/path
        convention as onShmClicked (f"/tmp/{filename}")."""
        item = self.file_list_widget.currentItem()
        if item is None:
            self.show_error("Select a SHM in the list on the left first")
            return
        path = f"/tmp/{self.itemName(item)}"
        if which == 1:
            self.latencyShm1Edit.setText(path)
        else:
            self.latencyShm2Edit.setText(path)

    @staticmethod
    def _latency_tmux_name(path1, path2):
        """Deterministic, identifiable tmux session name for a given SHM
        pair, e.g. daoLatency_wfsIm_dmCmd - stable across Start/Stop so
        restarting on the same pair reuses (and cleanly replaces) the
        same session instead of piling up orphans."""
        def base(p):
            name = os.path.basename(p)
            for suffix in (".im.shm", ".shm"):
                if name.endswith(suffix):
                    name = name[: -len(suffix)]
                    break
            return ''.join(c if c.isalnum() else '_' for c in name)
        return f"daoLatency_{base(path1)}_{base(path2)}"

    def start_latency_measurement(self):
        """Launch daoTimeDiff (the real, merged-with-Stat implementation) in
        its own tmux session, then start polling the SHMs it publishes."""
        path1 = self.latencyShm1Edit.text()
        path2 = self.latencyShm2Edit.text()
        if not path1 or not path2:
            self.show_error("Select both SHM 1 and SHM 2 first")
            return

        sessionName = self._latency_tmux_name(path1, path2)
        measName = f"/tmp/{self._latency_tmux_name(path1, path2)}.im.shm"

        cmd = (f"daoTimeDiff -S {path1} {path2} "
               f"{measName} "
               f"-n {self.latencyPopSizeSpin.value()} -L")
        try:
            # Replace any stale session with the same (deterministic) name first.
            subprocess.run(f"tmux kill-session -t {sessionName}", shell=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            result = subprocess.run(f'tmux new-session -d -s {sessionName} "{cmd}"',
                                     shell=True, capture_output=True, text=True)
            if result.returncode != 0:
                self.show_error(f"Could not start tmux session: {result.stderr}")
                return
        except Exception as e:
            self.show_error(f"Could not start daoTimeDiff: {e}")
            return

        self.latencyTmuxSession = sessionName
        self.latencyMeasShmName = measName
        # same Avg/Rms/Array naming convention as daoToolsInsertShmNamePrefix
        base, ext = measName[: -len(".im.shm")], ".im.shm"
        self.latencyAvgShmName = base + "Avg" + ext
        self.latencyRmsShmName = base + "Rms" + ext
        self.latencyArrayShmName = base + "Array" + ext
        self.latencyMeasShm = self.latencyAvgShm = self.latencyRmsShm = self.latencyArrayShm = None
        self.latencyLastCounter = None

        self.latencyCurve.setData([], [])
        self.latencyHistCurve.setData([], [])
        self.latencyStatsLabel.setText("AVG: --   RMS: --   n: 0")
        self.latencySessionLabel.setText(f"tmux session: {sessionName}  (cmd: {cmd})")
        self.latencyStartButton.setEnabled(False)
        self.latencyStopButton.setEnabled(True)
        self.latencyTimer.start()

    def stop_latency_measurement(self):
        """Kill the tmux session (and with it, daoTimeDiff running inside),
        stop polling."""
        self.latencyTimer.stop()
        if self.latencyTmuxSession:
            subprocess.run(f"tmux kill-session -t {self.latencyTmuxSession}", shell=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.latencySessionLabel.setText(
            f"tmux session: {self.latencyTmuxSession} (stopped)" if self.latencyTmuxSession else "tmux session: --")
        self.latencyTmuxSession = None
        self.latencyStartButton.setEnabled(True)
        self.latencyStopButton.setEnabled(False)

    def update_latency_measurement(self):
        """Timer tick: attach to daoTimeDiff's measurement/Avg/Rms/Array SHMs
        (it needs a moment to create them after tmux launches it, so this
        retries silently until they appear), then, once a new sample is
        published, read and display it. daoTimeDiff itself owns the rolling
        window (Array, chronologically ordered, exactly -n elements once
        full) and the AVG/RMS - this is a pure reader, no buffering or
        recomputation on the Python side."""
        if self.latencyMeasShm is None:
            try:
                self.latencyMeasShm = dao.shm(self.latencyMeasShmName)
                self.latencyAvgShm = dao.shm(self.latencyAvgShmName)
                self.latencyRmsShm = dao.shm(self.latencyRmsShmName)
                self.latencyArrayShm = dao.shm(self.latencyArrayShmName)
            except Exception:
                return  # daoTimeDiff hasn't created the SHMs yet - try again next tick

        try:
            counter = self.latencyMeasShm.get_counter()
        except Exception as e:
            self.stop_latency_measurement()
            self.show_error(f"SHM Latency: lost the measurement SHM ({e})")
            return
        if self.latencyLastCounter is not None and counter == self.latencyLastCounter:
            return
        self.latencyLastCounter = counter

        try:
            avg = float(np.ravel(self.latencyAvgShm.get_data())[0])
            rms = float(np.ravel(self.latencyRmsShm.get_data())[0])
            # Array SHM's own write counter tracks exactly how many of its
            # popSize slots are valid so far (same growth as daoTimeDiff's
            # circCount) - avoid plotting the zero-filled tail before the
            # window first fills.
            popSize = self.latencyArrayShm.get_data().size
            n = min(self.latencyArrayShm.get_counter(), popSize)
            arr = np.ravel(self.latencyArrayShm.get_data())[:n]
        except Exception:
            return  # transient read race - just wait for the next tick

        self.latencyStatsLabel.setText(
            f"AVG: {avg:9.3f} us   RMS: {rms:9.3f} us   n: {n}/{popSize}")

        # Scatter of the raw rolling buffer, AVG/RMS (from daoTimeDiff's own
        # SHMs, not recomputed here) drawn as reference lines on top of it.
        self.latencyCurve.setData(np.arange(n), arr)
        self.latencyAvgLine.setPos(avg)
        self.latencyAvgPlusLine.setPos(avg + rms)
        self.latencyAvgMinusLine.setPos(avg - rms)
        for ln in (self.latencyAvgLine, self.latencyAvgPlusLine, self.latencyAvgMinusLine):
            ln.show()

        # Histogram of the same buffer. Bin count capped and tied to n so it
        # stays meaningful (and cheap) from the very first few samples.
        nbins = int(np.clip(n // 2, 5, 40))
        counts, edges = np.histogram(arr, bins=nbins)
        self.latencyHistCurve.setData(edges, counts)

    # semaphore cells: (background, text, border) for the dark / light theme
    SEM_COLORS = {
        False: {"free": ("#2a2a2a", "#8c8c8c", "#444444"),
                "used": ("#1f5130", "#ffffff", "#3fae63"),
                "unknown": ("#5a4413", "#ffffff", "#c99a2e")},
        True:  {"free": ("#ffffff", "#707070", "#c8c8c8"),
                "used": ("#d3f0db", "#0b3a1a", "#2f9e55"),
                "unknown": ("#fbe9c2", "#4a3300", "#c99a2e")},
    }

    def setup_semaphore_tab(self):
        """Setup the semaphores tab: which semaphores of the selected SHM readers
        wait on, and which processes (each reader has its own), in blocks of 8."""
        self.semTab = QWidget()
        layout = QVBoxLayout()
        self.semSummary = QLabel("Select an SHM")
        self.semSummary.setStyleSheet("font-weight: bold;")
        self.semGrid = QHBoxLayout()
        self.semGrid.setSpacing(12)
        self.semGrid.setContentsMargins(0, 0, 0, 0)
        self.semCells = []
        grid = QWidget()
        grid.setLayout(self.semGrid)
        scroll = QScrollArea()                      # a short panel scrolls, never squeezes the cells
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(grid)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)
        layout.addWidget(self.semSummary)
        layout.addWidget(scroll)
        self.semTab.setLayout(layout)
        self.tabWidget.addTab(self.semTab, "Semaphores")
        self.semLight = LIGHT

        # refreshed while the tab is shown
        self.semTimer = QTimer(self)
        self.semTimer.setInterval(1000)
        self.semTimer.timeout.connect(self.update_semaphores)

    def _sem_cells(self, nsem):
        """One cell per semaphore, in columns of 8 (0-7, 8-15, ...)."""
        if len(self.semCells) == nsem:
            return
        while self.semGrid.count():
            item = self.semGrid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.semCells = []
        for first in range(0, nsem, 8):
            block = QWidget()
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(2)
            for sem in range(first, min(first + 8, nsem)):
                cell = QLabel()
                cell.setTextFormat(Qt.RichText)
                cell.setMinimumWidth(300)
                cell.setFixedHeight(cell.fontMetrics().height() + 1)
                col.addWidget(cell)
                self.semCells.append(cell)
            col.addStretch()
            block.setLayout(col)
            self.semGrid.addWidget(block)
        self.semGrid.addStretch()

    def _sem_cell(self, cell, sem, state, pids):
        bg, fg, border = self.SEM_COLORS[self.semLight][state]
        cell.setStyleSheet(f"QLabel {{ background-color: {bg}; color: {fg}; border: 1px solid {border};"
                           f" border-radius: 3px; padding: 0px 8px; }}")
        if state == "free":
            cell.setText(f"<b>{sem:2d}</b>&nbsp;&nbsp;free")
            cell.setToolTip("")
        elif state == "unknown":
            cell.setText(f"<b>{sem:2d}</b>&nbsp;&nbsp;in use &middot; process not visible")
            cell.setToolTip("Taken by a process of another user (or not on Linux)")
        else:
            more = f" +{len(pids) - 1}" if len(pids) > 1 else ""
            cmd = process_command(pids[0])
            cell.setText(f"<b>{sem:2d}</b>&nbsp;&nbsp;in use{more} &middot; PID {pids[0]} &middot; "
                         f"{short_command(cmd)}")
            cell.setToolTip("\n".join(f"PID {pid}: {process_command(pid)}" for pid in pids))

    def update_semaphores(self):
        """Fill the semaphores tab for the selected SHM."""
        if not self.shm:
            self.semSummary.setText("Select an SHM")
            self._sem_cells(0)
            return
        if not hasattr(self.shm, "sem_users"):
            self.semSummary.setText("Needs a daoBase with automatic semaphores (shm.sem_users)")
            self._sem_cells(0)
            return
        try:
            users = self.shm.sem_users()
            nsem = self.shm.image.md.contents.sem
        except Exception as e:
            self.semSummary.setText(f"Cannot read the semaphores: {e}")
            return
        self.semSummary.setText(f"{nsem} semaphores: {len(users)} in use, {nsem - len(users)} free")
        self._sem_cells(nsem)
        for sem, cell in enumerate(self.semCells):
            if sem not in users:
                self._sem_cell(cell, sem, "free", [])
            elif not users[sem]:
                self._sem_cell(cell, sem, "unknown", [])
            else:
                self._sem_cell(cell, sem, "used", users[sem])

    def setup_timers(self):
        """Setup application timers."""
        # Timer for updating visualization
        self.timer = QTimer()
        self.timer.timeout.connect(self.on_timer_triggered)

    def setup_connections(self):
        """Setup signal-slot connections."""
        self.file_list_widget.itemClicked.connect(self.onShmClicked)
        self.file_list_widget.selectionModel().selectionChanged.connect(self.onShmSelectionChanged)
        self.loadButton.clicked.connect(self.loadFile)
        self.snapshot_SaveButton.clicked.connect(self.snapshot_SaveFunction)
        self.snapshot_LoadButton.clicked.connect(self.snapshot_LoadFunction)
        self.tabWidget.currentChanged.connect(self.on_tab_changed)

    def show_create_shm_dialog(self):
        """Show dialog for creating shared memory."""
        dialog = CreateShmDialog(self)
        if dialog.exec_():
            values = dialog.get_values()
            self.create_shared_memory(values["name"], values["shape"], values["dtype"])

    def create_shared_memory(self, name, shape_str, dtype_str):
        """Create a shared memory array with the given parameters."""
        if not shape_str:
            self.show_error("Shape cannot be empty.")
            return
            
        try:
            shape = tuple(map(int, shape_str.split(',')))
            if len(shape) < 1 or len(shape) > 3:
                raise ValueError("Shape must have 1 to 3 dimensions.")
        except ValueError as e:
            self.show_error(f"Invalid shape format: {e}")
            return

        # Remove zero dimensions from shape
        shape = tuple(dim for dim in shape if dim > 0)
        if not shape:
            self.show_error("Shape cannot have zero dimensions.")
            return

        # Adjust shape based on dimensions
        if len(shape) == 1:
            shape = (shape[0], 1)
        
        # Create array and shared memory
        try:
            array = np.zeros(shape, dtype=dtype_str)
            filename = f'/tmp/{name}.im.shm'
            shm = dao.shm(filename, array, logLevel=0)
            QMessageBox.information(self, "Success", f"Shared memory created with shape {shape} and dtype {dtype_str}")
            self.updateFileList()
        except Exception as e:
            self.show_error(f"Failed to create shared memory: {e}")

    def updateFileList(self):
        """Update the list of shared memory files."""
        self.file_list_widget.clear()
        
        # Get updated file list
        fileList = self.dir.entryInfoList(self.filters, QDir.Files)
        
        # Populate table: each item keeps its file name (Qt.UserRole), its text adds the
        # shape, type and rate (refreshListInfo)
        for fileInfo in fileList:
            filename = fileInfo.fileName()
            item = QListWidgetItem(filename)
            item.setData(Qt.UserRole, filename)
            self.file_list_widget.addItem(item)
        self.refreshListInfo()
        
        # Apply current search filter
        self.filter_files()

    @staticmethod
    def itemName(item):
        """The file name of an item of the SHM list."""
        name = item.data(Qt.UserRole)
        return name if name else item.text()

    def refreshListInfo(self):
        """Shape, type and update rate of each SHM of the list, from its header (dao.shm_info:
        no SHM opened, no semaphore, no GPU attach)."""
        shm_info = getattr(dao, "shm_info", None)          # a daoBase with daoShmInfo
        if shm_info is None:
            return
        now = time.monotonic()
        names = [self.itemName(self.file_list_widget.item(r)) for r in range(self.file_list_widget.count())]
        counts = {}
        for row, name in enumerate(names):
            item = self.file_list_widget.item(row)
            item.setText(name[:-7] if name.endswith(".im.shm") else name)
            info = shm_info(f"/tmp/{name}")
            if info is None:
                item.setData(SHM_INFO_ROLE, None)
                item.setToolTip(f"{name}: not ready, or not a dao SHM")
                continue
            hz = ""
            prev = self._listCounts.get(name)
            if prev is not None and now > prev[1]:
                hz = "%.0f Hz" % max(0.0, (info["cnt0"] - prev[0]) / (now - prev[1]))
            counts[name] = (info["cnt0"], now)
            shape = "x".join(str(n) for n in info["shape"])
            dtype = np.dtype(info["dtype"]).name if info["dtype"] is not None else "?"
            item.setData(SHM_INFO_ROLE, (shape, dtype, hz, "GPU" if info["gpu"] else ""))
            item.setToolTip("%s: %s %s, cnt0 %d%s" % (name, shape, dtype, info["cnt0"],
                            ", FIFO %d" % info["fifo_size"] if info["fifo_size"] > 1 else ""))
        self._listCounts = counts
        # once: the list wide enough for the names and the columns (the rate included)
        if counts and not self._listWidthSet and hasattr(self, "top_splitter"):
            fm = self.file_list_widget.fontMetrics()
            longest = max(fm.horizontalAdvance(self.file_list_widget.item(r).text())
                          for r in range(self.file_list_widget.count()))
            need = min(longest, fm.horizontalAdvance("x" * 28)) + sum(ShmListDelegate.widths(fm)) + 4 * 6 \
                + self.file_list_widget.verticalScrollBar().sizeHint().width() + 20
            sizes = self.top_splitter.sizes()
            if sum(sizes) > 0 and sizes[0] < need:
                self.top_splitter.setSizes([need, max(200, sum(sizes) - need)])
            self._listWidthSet = sum(sizes) > 0

    def onShmSelectionChanged(self):
        """ Handle when the user changes the cell selected in the shm table """
        numShmsSelected = len(self.file_list_widget.selectionModel().selectedRows())
        
        if numShmsSelected == 1:
            self.addDaqSrcBtn.setText("Add Shm")
        elif numShmsSelected > 1:
            self.addDaqSrcBtn.setText("Add Shms")
        else:
            self.addDaqSrcBtn.setText("Add File")
            
    def onShmClicked(self, item):
        """Handle cell click in the file table."""
        if self.timer.isActive():           
            self.timer.stop()
            
        if self.shm: 
            self.shm.close()  # Properly close resources
            self.shm = None
            
            # Force garbage collection
            # time.sleep(0.1)
            gc.collect()
            
        try:
            filename = self.itemName(item)
            
            # Open the shared memory
            self.shm = dao.shm(f"/tmp/{filename}", logLevel=0)
            self.lastCounter = self.shm.get_counter()
            self._shmName = filename
            self._rate = 0.0
            self._rateRef = (time.monotonic(), self.lastCounter)
            self._metaStats = ("", "")
            
            # reset and show quick-record form for this shm.
            self.quickRecSampleInput.setValue(1)
            self.quickRecPathInput.setText("")
            self.quickRecSampleInput.show()
            self.quickRecPathInput.show()
            self.quickRecordButton.show()
            
            # Update metadata and selected files list
            self.updateMetadata(filename, 0.0, self.shm.get_data())
            if self.tabWidget.currentWidget() is self.semTab:
                self.update_semaphores()
            
            # Determine visualization type based on data shape
            data = self.shm.get_data()
            self.dataCounter = self.shm.get_counter()

            if np.shape(data) == (1, 1):
                self.TABLE = True
                self.FLAT = False
            elif np.min(data.shape) == 1:
                self.FLAT = True
                self.TABLE = False
            else:
                self.FLAT = False
                self.TABLE = False
                
            # Update visualization
            self.update_visualization()
            
            # Start update timer
            self.timer.start(100) 
            
            # Update status bar
            self.statusBar.showMessage(f"Loaded {filename}")
            
        except Exception as e:
            self.show_error(f"Error loading file: {e}")

    def update_visualization(self):
        """Update the visualization widget based on data type."""
        if self.shm is None:
            return

        # Remove existing slice selector if it exists
        if hasattr(self, 'slice_widget') and self.slice_widget is not None:
            self.statusBar.removeWidget(self.slice_widget)
            self.slice_widget = None
            self.slice_selector = None

        index = self.top_splitter.indexOf(self.graphWidget)
        if self.graphWidget:
            self.graphWidget = None
            gc.collect()

        if self.TABLE or self.ShowTable:
            model = NumpyTableModel(self.shm.get_data(), shm=self.shm)
            self.graphWidget = QTableView()
            self.graphWidget.setModel(model)
        else:
            self.graphWidget = magicplot.MagicPlot()
            
        self.top_splitter.replaceWidget(index, self.graphWidget)

        # Check if data is 3D and set up slice selector
        data = self.shm.get_data()
        self.is_3d = len(data.shape) == 3

        if self.is_3d:
            # Create new slice selector
            slice_layout = QHBoxLayout()
            slice_label = QLabel("Slice:")
            self.slice_selector = QSpinBox()
            self.slice_selector.setRange(0, data.shape[0]-1)
            self.slice_selector.setValue(self.current_slice)
            self.slice_selector.valueChanged.connect(self.update_slice)
            
            slice_layout.addWidget(slice_label)
            slice_layout.addWidget(self.slice_selector)
            slice_layout.addStretch()
            
            # Add the slice selector to the main window's status bar
            self.slice_widget = QWidget()
            self.slice_widget.setLayout(slice_layout)
            self.statusBar.addPermanentWidget(self.slice_widget)

        # Bar plot only makes sense for 1D data
        self.bar_plot_action.setEnabled(self.FLAT and not (self.TABLE or self.ShowTable))

        # Update visualization data
        if not (self.TABLE or self.ShowTable):
            if self.FLAT:
                self.barItem = None
                data = self.shm.get_data().flatten()
                if self.BAR:
                    self.im = None
                    self.graphWidget.plotMode = 1
                    self.barItem = pg.BarGraphItem(x=np.arange(len(data)), height=data, width=0.8, brush='c')
                    self.graphWidget.plotView.addItem(self.barItem)
                    self.graphWidget.plotItems.append(self.barItem)
                else:
                    self.im = self.graphWidget.getDataItem()
                    self.im.setData(data)
            else:
                self.im = self.graphWidget.getImageItem()
                data = self.shm.get_data()
                if self.is_3d:
                    rotated_data = self._apply_rotation(data[self.current_slice])
                else:
                    rotated_data = self._apply_rotation(data)
                self.im.setData(rotated_data)
                
            self.graphWidget.updatePanBounds()
            self.graphWidget.viewBox.autoRange()

    def _update_1d_display(self, data):
        """Push new 1D data to whichever visual (line or bar) is currently active."""
        if self.BAR and self.barItem is not None:
            self.barItem.setOpts(x=np.arange(len(data)), height=data)
        else:
            self.im.setData(data)

    def toggle_bar_plot(self):
        """Toggle between line and bar plot display for 1D data."""
        self.BAR = self.bar_plot_action.isChecked()
        if self.shm and self.FLAT and not (self.TABLE or self.ShowTable):
            self.update_visualization()

    def update_slice(self, value):
        """Update the displayed slice for 3D data."""
        if self.shm and self.is_3d and not (self.TABLE or self.ShowTable):
            self.current_slice = value
            rotated_data = self._apply_rotation(self.shm.get_data()[value])
            self.im.setData(rotated_data)
            self.graphWidget.updatePanBounds()

    def on_timer_triggered(self):
        """Timer tick: the counter first (daoShmGetCounter, under a microsecond); the frame
        is read once, and only when the counter changed; the rate is measured over >= 0.5 s."""
        if not self.shm:
            return

        try:
            now = time.monotonic()
            self.newCounter = self.shm.get_counter()
            diff = self.newCounter - self.lastCounter
            self.lastCounter = self.newCounter
            t0, c0 = getattr(self, "_rateRef", (now, self.newCounter))
            if now - t0 >= 0.5:
                self._rate = max(0.0, (self.newCounter - c0) / (now - t0))
                self._rateRef = (now, self.newCounter)
            elif not hasattr(self, "_rateRef"):
                self._rateRef = (now, self.newCounter)

            if diff == 0:
                if now - getattr(self, "_metaShown", 0.0) >= 0.5:
                    self.updateMetadata(self._shmName, getattr(self, "_rate", 0.0))
                return

            data = self.shm.get_data()                      # one copy per new frame
            self.updateMetadata(self._shmName, getattr(self, "_rate", 0.0), data)
            if self.TABLE or self.ShowTable:
                # keep the model (and a cell being edited): new values, same model
                if self.graphWidget.state() != QAbstractItemView.EditingState:
                    model = self.graphWidget.model()
                    if isinstance(model, NumpyTableModel) and model._data.shape == np.shape(data):
                        model._data = data
                        model.dataChanged.emit(model.index(0, 0),
                                               model.index(model.rowCount() - 1, model.columnCount() - 1))
                    else:
                        self.graphWidget.setModel(NumpyTableModel(data, self.shm))
            elif self.FLAT:
                self._update_1d_display(data.flatten())
            else:
                if self.is_3d:
                    rotated_data = self._apply_rotation(data[self.current_slice])
                else:
                    rotated_data = self._apply_rotation(data)
                self.im.setData(rotated_data)
        except Exception as e:
            self.timer.stop()
            self.show_error(f"Error updating data: {e}")

    def record_file(self, filename, frames):
        """ Perform a quick record of the shm - this saved N samples to a numpy file """
        if not self.shm:
            self.show_error("No shared memory selected")
            return
            
        if not filename:
            self.show_error("No output path specified")
            return
            
        if frames == 0:
            self.show_error("No frames to record")
            return
            
        try:
            data = self.shm.get_data()
            
            # Handle single vs. multiple frames
            if frames == 1:
                buffer = data
            else:
                buffer = np.zeros((frames, *data.shape), dtype=data.dtype)
                self.statusBar.showMessage(f"Recording {frames} frames...")
                for i in range(frames):
                    buffer[i] = self.shm.get_data(check=True)
                    if i % 10 == 0:  # Update status every 10 frames
                        self.statusBar.showMessage(f"Recording frames: {i+1}/{frames}")
                    QApplication.processEvents()  # Keep UI responsive
            
            # Save to file
            np.save(filename, buffer)
            self.statusBar.showMessage(f"Data saved to {filename}")
            
        except Exception as e:
            self.show_error(f"Error saving data: {e}")

    def daqAddSource(self, configUI):
        '''  Adds shared-memory(s) or a file to the DAQ configuration tab '''
        self.daqWidgetArea.addWidget(configUI)
        daqViewItem = QTreeWidgetItem(self.daqViewSrcsLeaf, [configUI.source])
        daqViewItem.setData(0, Qt.UserRole, self.daqWidgetArea.indexOf(configUI))
        self.daqSourceNames.append(configUI.source)
        self.daqView.expandItem(self.daqViewSrcsLeaf)
    
    def daqAddBtnCallback(self):
        ''' Adds shared-memory(s) or a file to the DAQ configuration tab from UI '''
        selectedShms = self.file_list_widget.selectedItems()
        if len(selectedShms):
            for shmItem in selectedShms:
                shmSource = f"/tmp/{self.itemName(shmItem)}"
                if not shmSource in self.daqSourceNames:
                    configUI = SmemDaqConfig(shmSource)
                    self.daqAddSource(configUI)
        else:
            fileSource, _ = QFileDialog.getOpenFileName(self, "Select File", os.getcwd())
            if fileSource and (fileSource not in self.daqSourceNames):
                configUI = FileDaqConfig(fileSource)
                self.daqAddSource(configUI)

    def displayDaqConfig(self, item, column):
        ''' Presents the config UI of the selected DAQ item '''
        index = item.data(0, Qt.UserRole)
        if index != None:
            self.daqWidgetArea.setCurrentIndex(index)

    def initDaqConfig(self):
        ''' Ensures all DAQ config UI state is reset and then restores back to initial state '''
        # wipe config UIs.
        uiWidgets = [self.daqWidgetArea.widget(i) for i in range(self.daqWidgetArea.count())]
        for w in uiWidgets: self.daqWidgetArea.removeWidget(w)

        # reset DAQ view.
        self.daqView.clear()
        
        # reset source names list
        self.daqSourceNames.clear()
        
        # reset to initial state 
        sessionConfigUI = DaqSessionConfig()
        self.daqWidgetArea.addWidget(sessionConfigUI)
        QTreeWidgetItem(self.daqView, ["DAQ Session"]).setData(0, Qt.UserRole, self.daqWidgetArea.indexOf(sessionConfigUI))
        self.daqViewSrcsLeaf = QTreeWidgetItem(self.daqView, ["DAQ Sources"])

    def deleteDaqSrc(self):
        # ensure a DAQ source was selected to delete.
        if self.daqView.selectedItems() == 0:
            return
        
        item = self.daqView.selectedItems()[0]
        if item.parent() != self.daqViewSrcsLeaf:
            return
        
        # delete its UI widget.
        index = item.data(0, Qt.UserRole)
        w = self.daqWidgetArea.widget(index)
        self.daqWidgetArea.removeWidget(w)
        
        # remove source from lookup
        self.daqSourceNames.remove(w.source)
        
        # rebuild view to obtain correct indicies.
        self.daqViewSrcsLeaf.takeChildren()
        for  i in range(1, self.daqWidgetArea.count()):
            w = self.daqWidgetArea.widget(i)
            QTreeWidgetItem(self.daqViewSrcsLeaf, [w.source]).setData(0, Qt.UserRole, self.daqWidgetArea.indexOf(w))

    def exportDaqConfig(self) -> dict:
        ''' Export DAQ config to Python object '''
        config = {"sources": []}
            
        for i in range(self.daqWidgetArea.count()):
            configUI = self.daqWidgetArea.widget(i)
                
            if isinstance(configUI, DaqSessionConfig):
                config["root_storage"] = configUI.pathDisplay.text()
            elif isinstance(configUI, FileDaqConfig):
                config["sources"].append({
                    # required params
                    "uri": f"file://{configUI.pathDisplay.text()}"
                })
            elif isinstance(configUI, SmemDaqConfig):
                params = {
                    # required params
                    "uri": f"smem://{configUI.pathDisplay.text()}",
                        
                    # optional params
                    "format": configUI.formatInput.currentText(),
                    "metadata_only": configUI.metadataOnlyInput.isChecked(),
                    "eager_start": configUI.eagerStartInput.isChecked()
                }

                # omit parameters from export that aren't specified in UI.
                optional = lambda val: val if val != -1 else None
                if (param := optional(configUI.samplesInput.value())) and (param is not None):      params["samples"] = param
                if (param := optional(configUI.fileRolloverInput.value())) and (param is not None): params["file_rollover"] = param
                if (param := optional(configUI.daqAffinityInput.value())) and (param is not None):  params["daq_affinity"] = param
                if (param := optional(configUI.sinkAffinityInput.value())) and (param is not None): params["sink_affinity"] = param
                if (param := optional(configUI.bufferLimitInput.value())) and (param is not None):  params["buffer_limit"] = param

                #
                config["sources"].append(params)
            else:
                raise RuntimeError(f"unknown config widget {configUI}")
                
        return config

    def exportDaqConfigToFile(self):
        ''' Allows the user to select a output location and saves the current DAQ config to disk '''
        filepath, _ = QFileDialog.getSaveFileName(
            self,
            "Save DAQ Config File",
            os.getenv("DAODATA", os.getcwd()),
            "YAML Files (*.yml *.yaml);;All Files (*)"
        )
        
        if not filepath:
            return
        
        try:
            with open(filepath, "w") as file:
                yaml.safe_dump(self.exportDaqConfig(), file)
        except Exception as e:
            self.show_error(f"failed to export DAQ configuration to disk: {e}")
            return

    def importDaqConfig(self):
        ''' Allows the user to select a DAQ config file and loads it into the DAQ UI tab '''
        filepath, _ = QFileDialog.getOpenFileName(
            self,
            "Select DAQ Config File",
            os.getenv("DAODATA", os.getcwd()),
            "YAML Files (*.yml *.yaml);;All Files (*)"
        )
        
        if not filepath:
            return
        
        self.initDaqConfig() # wipes current config to clean slate.
        
        try:
            with open(filepath, "r") as file:
                config = yaml.safe_load(file)
                
                # load DAQ session config.
                node = config
                sessionUI = self.daqWidgetArea.widget(0)
                sessionUI.pathDisplay.setText(node["root_storage"])
                
                # load each DAQ source config
                node = config["sources"]
                for sourceConfig in node:
                    optional = lambda name: sourceConfig[name] if name in sourceConfig else None
                        
                    uri = sourceConfig["uri"]
                    uriClass, uriPath = uri.split("://")
                    if uriClass == "smem":
                        # required params..
                        smemUI = SmemDaqConfig(uriPath)
                        
                        # optional params..
                        formatInput = optional("format")
                        metadataOnlyParam = optional("metadata_only")
                        samplesParam = optional("samples")
                        fileRolloverParam = optional("file_rollover")
                        daqAffinityParam = optional("daq_affinity")
                        sinkAffinityParam = optional("sink_affinity")
                        bufferLimitParam = optional("buffer_limit")
                        eagerStartParam = optional("eager_start")
                        
                        if formatInput != None:         smemUI.formatInput.setCurrentText(formatInput)                        
                        if metadataOnlyParam != None:   smemUI.metadataOnlyInput.setChecked(metadataOnlyParam)
                        if samplesParam != None:        smemUI.samplesInput.setValue(samplesParam)
                        if fileRolloverParam != None:   smemUI.fileRolloverInput.setValue(fileRolloverParam)
                        if daqAffinityParam != None:    smemUI.daqAffinityInput.setValue(daqAffinityParam)
                        if sinkAffinityParam != None:   smemUI.sinkAffinityInput.setValue(sinkAffinityParam)
                        if bufferLimitParam != None:    smemUI.bufferLimitInput.setValue(bufferLimitParam)
                        if eagerStartParam != None:     smemUI.eagerStartInput.setChecked(eagerStartParam)
                    
                        self.daqAddSource(smemUI)
                    elif uriClass == "file":
                        # required params..
                        fileUI = FileDaqConfig(uriPath)

                        self.daqAddSource(fileUI)
                    else:
                        raise RuntimeError(f"invalid URI class '{uriClass}' for source '{uri}'")
                
        except Exception as e:
            self.show_error(f"failed to import DAQ configuration: {e}")
            return

    def daqSync(self):
        ''' Periodically invoked by the DAQ timer when a session is in progress to sync the UI with the DAQ tool '''
        try:
            if getattr(self, "_daqClient", None) is None:
                self._daqClient = DAQClient()                # one client, reused
            client = self._daqClient
            if client.state() == DAQState.Ready:
                self.daqBtn.clicked.disconnect(self.finishDaq)
                self.daqBtn.clicked.connect(self.startDaq)
                self.daqBtn.setText("Start DAQ")
                self.daqTimer.stop()
        except Exception as e:
             self._daqClient = None
             self.daqTimer.stop()
             self.show_error(f"failed to sync DAQ session: {e}")

    def startDaq(self):
        ''' Uses the daoDAQ tool to carry out a DAQ session '''
        try:
            client = DAQClient()
            daqConfigString = yaml.dump(self.exportDaqConfig())
            client.daq_session_configure_upload(daqConfigString)
            client.daq_session_configure_apply()
            client.daq_session_begin()
        except Exception as e:
            self.show_error(f"failed to start DAQ session: {e}")
        else:
            self.daqBtn.setText("Finish DAQ")
            self.daqBtn.clicked.disconnect(self.startDaq)
            self.daqBtn.clicked.connect(self.finishDaq)
            self.daqTimer.start()
            
    def finishDaq(self):
        ''' Finishes the current DAQ session '''
        try:
            client = DAQClient()
            client.daq_session_finish()
        except Exception as e:
            self.show_error(f"failed to finish DAQ session: {e}")
        finally:
            self.daqTimer.stop()
            self.daqBtn.clicked.disconnect(self.finishDaq)
            self.daqBtn.clicked.connect(self.startDaq)
            self.daqBtn.setText("Start DAQ")
            
    def openLoadFileDialog(self, event):
        """Open file dialog for loading."""
        options = QFileDialog.Options()
        fileName, _ = QFileDialog.getOpenFileName(
            self, "Load File", "", 
            "All Files (*);;Numpy Files (*.npy)", options=options
        )
        if fileName:
            self.loadFilenameEdit.setText(fileName)

    def openLoadSnapshotDialog(self, event):
        """Open file dialog for snapshot loading."""
        options = QFileDialog.Options()
        fileName, _ = QFileDialog.getOpenFileName(
            self, "Load snapshot", "", 
            "All Files (*);;dao_snapshot Files (*.dao)", options=options
        )
        if fileName:
            self.snapshot_FilenameEdit.setText(fileName)

    def openFolderDialog(self, event):
        """Open folder dialog for multi-record output."""
        options = QFileDialog.Options()
        folderName = QFileDialog.getExistingDirectory(self, "Select Folder", options=options)
        if folderName:
            self.multiRecordFilenameEdit.setText(folderName)

    def updateMetadata(self, filename, frequency=0, data=None):
        """Update the metadata display: the statistics of the frame given (computed once per
        new frame), else the last ones with the current rate."""
        if not self.shm:
            return
        self._metaShown = time.monotonic()
        try:
            if data is not None:
                stats = (f"- Shape: {data.shape}\n"
                         f"- Dtype: {data.dtype}\n")
                if np.issubdtype(data.dtype, np.number):
                    stats_tail = (f"- Min: {np.min(data)}\n"
                                  f"- Max: {np.max(data)}\n"
                                  f"- Mean: {np.mean(data)}\n"
                                  f"- Std Dev: {np.std(data)}\n")
                else:
                    stats_tail = ""
                self._metaStats = (stats, stats_tail)
            stats, stats_tail = getattr(self, "_metaStats", ("", ""))
            metadata = (
                f"Metadata for {filename}:\n"
                + stats
                + f"- Counter: {self.lastCounter}\n"
                f"- Update Frequency: {frequency:.2f} Hz\n"
                + stats_tail
            )
            self.metadataText.setText(metadata)

        except Exception as e:
            self.metadataText.setText(f"Error getting metadata: {e}")

    def updateMasterFileDisplay(self):
        """Update the master file label based on the selected item."""
        current_item = self.multiRecordList.currentItem()
        if current_item:
            self.masterFileLabel.setText(f"Selected Files: (Master: {current_item.text()})")
        else:
            self.masterFileLabel.setText("Selected Files: (No master selected)")

    def loadFile(self):
        """Load a file into shared memory."""
        if not self.shm:
            self.show_error("No shared memory selected")
            return
            
        filename = self.loadFilenameEdit.text()
        if not filename:
            self.show_error("No file selected for loading")
            return
            
        try:
            # Load data based on file extension
            if filename.endswith('.npy'):
                data = np.load(filename)
            elif filename.endswith('.fits'):
                with fits.open(filename) as hdul:
                    # Get shared memory properties for matching
                    shm_data = self.shm.get_data()
                    shm_shape = shm_data.shape
                    shm_base_dtype = np.dtype(shm_data.dtype.kind + str(shm_data.dtype.itemsize))
                    
                    # Search through all HDUs to find matching data
                    data = None
                    matched_hdu_index = None
                    
                    for i, hdu in enumerate(hdul):
                        if hdu.data is not None and hasattr(hdu.data, 'shape'):
                            hdu_shape = hdu.data.shape
                            hdu_base_dtype = np.dtype(hdu.data.dtype.kind + str(hdu.data.dtype.itemsize))
                            
                            # Check if this HDU matches our requirements
                            if hdu_shape == shm_shape and hdu_base_dtype == shm_base_dtype:
                                data = hdu.data
                                matched_hdu_index = i
                                break
                    
                    if data is None:
                        # If no exact match found, provide detailed error information
                        error_msg = f"No matching HDU found in FITS file.\n"
                        error_msg += f"Required: shape {shm_shape}, dtype {shm_data.dtype}\n\n"
                        error_msg += "Available HDUs:\n"
                        
                        for i, hdu in enumerate(hdul):
                            if hdu.data is not None and hasattr(hdu.data, 'shape'):
                                error_msg += f"  HDU {i}: shape {hdu.data.shape}, dtype {hdu.data.dtype}\n"
                            else:
                                error_msg += f"  HDU {i}: No data or invalid shape\n"
                        
                        self.show_error(error_msg)
                        return
                    
                    # Show which HDU was used
                    self.statusBar.showMessage(f"Loading from HDU {matched_hdu_index} in {filename}")
            else:
                self.show_error("Unsupported file format")
                return
                
            # For FITS files, we've already verified compatibility during HDU selection
            # For other files, verify shape and dtype compatibility
            if not filename.endswith('.fits'):
                shm_data = self.shm.get_data()
                
                # Check shape compatibility
                if data.shape != shm_data.shape:
                    self.show_error(
                        f"Shape mismatch: Expected shape {shm_data.shape}, "
                        f"but got shape {data.shape}"
                    )
                    return
                
                # Check dtype compatibility (handle endianness differences)
                # Convert both dtypes to their basic type for comparison
                data_base_dtype = np.dtype(data.dtype.kind + str(data.dtype.itemsize))
                shm_base_dtype = np.dtype(shm_data.dtype.kind + str(shm_data.dtype.itemsize))
                
                if data_base_dtype != shm_base_dtype:
                    self.show_error(
                        f"Data type mismatch: Expected dtype {shm_data.dtype}, "
                        f"but got dtype {data.dtype}"
                    )
                    return
            
            # Convert data to match shared memory dtype if needed
            shm_data = self.shm.get_data()
            if data.dtype != shm_data.dtype:
                data = data.astype(shm_data.dtype)
                
            # Load data into shared memory
            self.shm.set_data(data)
            self.statusBar.showMessage(f"Data loaded from {filename}")
            
        except Exception as e:
            self.show_error(f"Error loading file: {e}")

    def showSetDataDialog(self):
        """Show dialog for setting data values."""
        if not self.shm:
            self.show_error("No shared memory selected")
            return
            
        dialog = SetDataDialog(self)
        if dialog.exec_():
            self.applySetDataOperation(dialog.get_values())
    
    def applySetDataOperation(self, options):
        """Apply the selected data operation."""
        if not self.shm:
            return
            
        try:
            data = self.shm.get_data()
            mode = options["mode"]
            
            if mode == "set_value":
                # Set all data to a specific value
                value = options["value"]
                result = np.full_like(data, value)
                self.statusBar.showMessage(f"Data set to {value}")
                
            elif mode == "randomize":
                # Randomize data between min and max values
                min_val = options["min"]
                max_val = options["max"]
                
                # Use appropriate random function based on data type
                if np.issubdtype(data.dtype, np.integer):
                    result = np.random.randint(
                        low=int(min_val), 
                        high=int(max_val) + 1,  # +1 because randint upper bound is exclusive
                        size=data.shape,
                        dtype=data.dtype
                    )
                else:
                    result = np.random.uniform(
                        low=min_val,
                        high=max_val,
                        size=data.shape
                    ).astype(data.dtype)
                
                self.statusBar.showMessage(f"Data randomized between {min_val} and {max_val}")
            
            # Update the shared memory
            self.shm.set_data(result)
            
        except Exception as e:
            self.show_error(f"Error setting data: {e}")

    def rotate_image(self):
        """Cycle through rotation angles: 0° -> 90° -> 180° -> 270° -> 0°."""
        # Cycle through rotation angles
        rotation_cycle = [0, 90, 180, 270]
        current_index = rotation_cycle.index(self.rotation_angle)
        next_index = (current_index + 1) % len(rotation_cycle)
        self.rotation_angle = rotation_cycle[next_index]
        
        # Update the button text
        self.rotate_action.setText(f"Rotate ({self.rotation_angle}°)")
        
        # Update the visualization if data is loaded
        if self.shm and not (self.TABLE or self.ShowTable):
            if self.FLAT:
                # For 1D data, just update without rotation
                self._update_1d_display(self.shm.get_data().flatten())
            else:
                # For 2D/3D data, apply rotation and update
                data = self.shm.get_data()
                if self.is_3d:
                    rotated_data = self._apply_rotation(data[self.current_slice])
                else:
                    rotated_data = self._apply_rotation(data)
                self.im.setData(rotated_data)
                self.graphWidget.updatePanBounds()
    
    def _apply_rotation(self, data):
        """Apply rotation to 2D array based on current rotation angle."""
        if self.rotation_angle == 0:
            return data
        elif self.rotation_angle == 90:
            return np.rot90(data, k=1)
        elif self.rotation_angle == 180:
            return np.rot90(data, k=2)
        elif self.rotation_angle == 270:
            return np.rot90(data, k=3)
        return data

    def toggle_view(self):
        """Toggle between table and graph views."""
        self.ShowTable = not self.ShowTable
        # self.tableButton.setText("Show as Graph" if self.ShowTable else "Show as Table")
        
        if self.shm:
            self.update_visualization()

    def snapshot_SaveFunction(self):
        """Save a snapshot of the system state."""
        filename = self.snapshot_FilenameEdit.text()
        if not filename:
            self.show_error("Please specify a snapshot filename")
            return
            
        try:
            process = subprocess.Popen(
                f'daoSnapshot.py create {filename}', 
                stdout=subprocess.PIPE, 
                stderr=subprocess.PIPE,
                text=True, 
                shell=True, 
                env=os.environ.copy()
            )
            output, error = process.communicate()
            
            if error:
                self.show_error(f"Error creating snapshot: {error}")
            else:
                self.statusBar.showMessage(f"Snapshot saved to {filename}")
                
        except Exception as e:
            self.show_error(f"Error saving snapshot: {e}")

    def snapshot_LoadFunction(self):
        """Load a system snapshot."""
        filename = self.snapshot_FilenameEdit.text()
        if not filename:
            self.show_error("Please specify a snapshot filename")
            return
            
        try:
            process = subprocess.Popen(
                f'daoSnapshot.py load {filename}', 
                stdout=subprocess.PIPE, 
                stderr=subprocess.PIPE,
                text=True, 
                shell=True, 
                env=os.environ.copy()
            )
            output, error = process.communicate()
            
            if error:
                self.show_error(f"Error loading snapshot: {error}")
            else:
                self.statusBar.showMessage(f"Snapshot loaded from {filename}")
                self.updateFileList()  # Refresh file list after loading snapshot
                
        except Exception as e:
            self.show_error(f"Error loading snapshot: {e}")

    def update_tmux_sessions(self):
        """Update the list of tmux sessions."""
        try:
            # Run tmux command to list all sessions
            process = subprocess.Popen(
                'tmux list-sessions -F "#{session_name}"',
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                shell=True
            )
            output, error = process.communicate()
            
            if process.returncode != 0:
                if "no server running" in error:
                    self.tmuxSessionList.clear()
                    self.statusBar.showMessage("No tmux server running")
                    return
                self.show_error(f"Error listing tmux sessions: {error}")
                return
                
            # Clear the list and add new sessions
            self.tmuxSessionList.clear()
            sessions = output.strip().split('\n')
            for session in sessions:
                if session:  # Skip empty lines
                    self.tmuxSessionList.addItem(session)
                    
            self.tabWidget.setTabText(4, f"Tmux Sessions ({len(sessions)})")
            self.statusBar.showMessage(f"Found {len(sessions)} tmux sessions")
            
        except Exception as e:
            self.show_error(f"Error updating tmux sessions: {e}")

    def connect_to_tmux_session(self):
        """Connect to the selected tmux session."""
        current_item = self.tmuxSessionList.currentItem()
        if not current_item:
            self.show_error("No tmux session selected")
            return
            
        session_name = current_item.text()
        try:
            # Different commands based on OS
            if sys.platform == "darwin":  # macOS
                # Launch a new Terminal window and connect to the tmux session
                cmd = f"osascript -e 'tell app \"Terminal\" to do script \"tmux attach -t {session_name}\"'"
            elif sys.platform.startswith("linux"):
                # Try to detect the terminal
                if os.environ.get('TERM_PROGRAM') == 'gnome-terminal':
                    cmd = f"gnome-terminal -- tmux attach -t {session_name}"
                elif os.environ.get('TERM_PROGRAM') == 'konsole':
                    cmd = f"konsole -e tmux attach -t {session_name}"
                else:
                    # Fallback to x-terminal-emulator
                    cmd = f"x-terminal-emulator -e tmux attach -t {session_name}"
            else:
                self.show_error("Unsupported OS for terminal launching")
                return

            # Execute the command to launch terminal
            subprocess.run(cmd, shell=True)
            self.statusBar.showMessage(f"Connected to tmux session: {session_name}")
            
        except Exception as e:
            self.show_error(f"Error connecting to tmux session: {e}")

    def on_tab_changed(self, index):
        """Handle tab change events."""
        if index == 4:  # Tmux Sessions tab
            self.update_tmux_sessions()
        if self.tabWidget.widget(index) is self.semTab:
            self.update_semaphores()
            self.semTimer.start()
        else:
            self.semTimer.stop()
        # the System tab reads /proc and NVML only while it is shown
        if SysInfoPanel is not None:
            if self.tabWidget.widget(index) is self.sysTab:
                self.sysTab.start()
            else:
                self.sysTab.stop()

    def show_error(self, message):
        """Show an error message dialog."""
        QMessageBox.critical(self, "Error", message)
        self.statusBar.showMessage(f"Error: {message}", 5000)

    def filter_files(self):
        """Filter the file table based on search text."""
        # Guard against calling before search_filter is created
        if not hasattr(self, 'search_filter') or self.search_filter is None:
            return
            
        search_text = self.search_filter.text().lower()
        
        for row in range(self.file_list_widget.count()):
            filenameItem = self.file_list_widget.item(row)
            if filenameItem:
                filename = self.itemName(filenameItem).lower()
                # Show row if search text is empty or if filename contains search text
                show_row = not search_text or search_text in filename
                self.file_list_widget.setRowHidden(row, not show_row)

def main():
    """Main application entry point."""
    global LIGHT
    parser = argparse.ArgumentParser(description="the DAO shared memories of /tmp, live (PyQt)",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--light", action="store_true", help="light theme (default: dark)")
    args, qt_args = parser.parse_known_args()
    sys.argv = [sys.argv[0]] + qt_args                # the rest goes to Qt
    light = args.light
    LIGHT = light

    app = QApplication(sys.argv)
    app.setApplicationDisplayName("DAO Shared Memory Viewer")
    app.setOrganizationName("DAO")
    app.setStyleSheet(make_stylesheet(light))
    if light:
        pg.setConfigOption('background', '#f0f0f0')
        pg.setConfigOption('foreground', '#000000')
    else:
        pg.setConfigOption('background', '#1e1e1e')
        pg.setConfigOption('foreground', '#cccccc')

    # Set application icon
    dao_root = os.getenv('DAOROOT')
    if dao_root:
        icon_path = os.path.join(dao_root, 'data/daoLogo.png')
        if os.path.exists(icon_path):
            app.setWindowIcon(QIcon(icon_path))
    
    # Handle Ctrl+C keyboard interrupt
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    
    # Create and show main window
    viewer = daoShmViewer()
    viewer.show()
    
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()