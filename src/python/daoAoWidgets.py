"""
daoAoWidgets.py — reusable pyqtgraph widgets for DAO AO control GUIs.

Generic (no project SHM names): a rich image widget (autoscale, colormaps,
pupil/illum contours, ROI 2x2 packing, mask attenuation, crosshair), a modes
bar-plot widget, a subprocess worker, and colormap helpers, so generated
pipelines (daoNewPipeline.py) and hand-written GUIs share one implementation.

    from daoAoWidgets import PgImageWidget, PgModesWidget, SubprocessWorker
"""
import re
import subprocess

import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore
from PyQt5.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton,
    QVBoxLayout, QWidget
)
from PyQt5.QtCore import QObject, QRunnable, pyqtSignal, pyqtSlot

pg.setConfigOption('background', '#1e1e1e')
pg.setConfigOption('foreground', '#cccccc')


def dao_logo(height=None, white=True):
    """The DAO logo ($DAOROOT/data/daoLogo.png, from daoBase) as a QPixmap, scaled to
    `height` pixels; white (on the dark theme) unless white=False. None when missing."""
    import os
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QPainter, QPixmap
    path = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if not os.path.exists(path):
        return None
    pix = QPixmap(path)
    if height:
        pix = pix.scaledToHeight(height, Qt.SmoothTransformation)
    if white:
        # white where the logo is, its own transparency kept
        out = QPixmap(pix.size())
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.drawPixmap(0, 0, pix)
        p.setCompositionMode(QPainter.CompositionMode_SourceIn)
        p.fillRect(out.rect(), Qt.white)
        p.end()
        pix = out
    return pix


def set_dao_icon(app):
    """The DAO logo as the application's window icon, as the daoTools GUIs."""
    from PyQt5.QtGui import QIcon
    pix = dao_logo(white=False)
    if pix is not None:
        app.setWindowIcon(QIcon(pix))


class ShOverlay:
    """Shack-Hartmann overlays on a PgImageWidget: the boxes, their centres, the reference
    spots, the centroids and the slopes (reference -> centroid, magnified), each with a
    checkbox (controls()).

    The SHMs of daoComputeCentroidRelativeRef: subApCentre (x of every box centre, then y,
    in pixels), ref (reference slopes, x then y) and the signal (slopes x then y, then flux
    and weight): reference spot = centre + ref, centroid = centre + ref + slope.
    """

    COLORS = {'boxes': '#808080', 'centres': '#bbbbbb', 'reference': '#66ff88',
              'centroids': '#ff6666', 'slopes': '#ffa500'}

    def __init__(self, canvas, centres, box):
        from PyQt5.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QWidget
        self.vb = canvas.vb
        centres = np.asarray(centres, dtype=float).ravel()
        self.n = centres.size // 2
        # pixel i covers [i, i + 1] in the view (x the column, y the row)
        self.cx, self.cy = centres[:self.n] + 0.5, centres[self.n:2 * self.n] + 0.5
        self.half = box / 2.0
        c = self.COLORS
        self.items = {
            'boxes': pg.PlotCurveItem(pen=pg.mkPen(c['boxes'], width=1), connect='pairs'),
            'centres': pg.ScatterPlotItem(pen=pg.mkPen(c['centres']), brush=pg.mkBrush(None), symbol='x', size=5),
            'reference': pg.ScatterPlotItem(pen=pg.mkPen(c['reference']), brush=pg.mkBrush(None), symbol='+', size=10),
            'centroids': pg.ScatterPlotItem(pen=pg.mkPen(c['centroids']), brush=pg.mkBrush(None), symbol='o', size=6),
            'slopes': pg.PlotCurveItem(pen=pg.mkPen(c['slopes'], width=2), connect='pairs'),
        }
        for it in self.items.values():
            it.setZValue(10)
            self.vb.addItem(it)
        # the boxes once, as the centroider takes them: round(centre) +- box // 2 (pixel
        # edges in the view), 4 segments each
        hb = int(box) // 2
        rx, ry = np.floor(centres[:self.n] + 0.5), np.floor(centres[self.n:2 * self.n] + 0.5)
        x0, x1, y0, y1 = rx - hb, rx + hb + 1, ry - hb, ry + hb + 1
        xs = np.stack([x0, x1, x1, x1, x1, x0, x0, x0], axis=1).ravel()
        ys = np.stack([y0, y0, y0, y1, y1, y1, y1, y0], axis=1).ravel()
        self.items['boxes'].setData(xs, ys)
        self.items['centres'].setData(self.cx, self.cy)
        # the controls: a checkbox per overlay, the slopes' magnification
        self.widget = QWidget()
        lay = QHBoxLayout(self.widget)
        lay.setContentsMargins(0, 0, 0, 0)
        self.checks = {}
        for name, on in (('boxes', True), ('centres', False), ('reference', True), ('centroids', True),
                         ('slopes', False)):
            cb = QCheckBox({'boxes': 'box', 'centres': 'centre', 'reference': 'ref',
                            'centroids': 'centroid', 'slopes': 'slope'}[name])
            cb.setToolTip({'boxes': 'the centroid boxes', 'centres': 'the boxes\' centres',
                           'reference': 'the reference spots (centre + reference slopes)',
                           'centroids': 'the measured centroids', 'slopes': 'reference -> centroid, magnified'}[name])
            cb.setChecked(on)
            cb.setStyleSheet(f'color: {c[name]};')
            cb.toggled.connect(lambda v, n=name: self.items[n].setVisible(v))
            self.items[name].setVisible(on)
            lay.addWidget(cb)
            self.checks[name] = cb
        self.gain = QComboBox()
        self.gain.addItems(['×1', '×5', '×20'])
        self.gain.setToolTip('magnification of the drawn slopes')
        lay.addWidget(self.gain)
        lay.addStretch()

    def controls(self):
        return self.widget

    def update(self, ref, signal):
        """New reference slopes and signal (the SHMs' data)."""
        n = self.n
        ref = np.asarray(ref, dtype=float).ravel()
        sig = np.asarray(signal, dtype=float).ravel()
        if ref.size < 2 * n or sig.size < 2 * n:
            return
        rx, ry = self.cx + ref[:n], self.cy + ref[n:2 * n]
        dx, dy = sig[:n], sig[n:2 * n]
        if self.checks['reference'].isChecked():
            self.items['reference'].setData(rx, ry)
        if self.checks['centroids'].isChecked():
            self.items['centroids'].setData(rx + dx, ry + dy)
        if self.checks['slopes'].isChecked():
            g = (1.0, 5.0, 20.0)[self.gain.currentIndex()]
            xs = np.stack([rx, rx + g * dx], axis=1).ravel()
            ys = np.stack([ry, ry + g * dy], axis=1).ravel()
            self.items['slopes'].setData(xs, ys)


class SubprocessWorker(QRunnable):
    def __init__(self, command):
        super().__init__()
        self.command = command
        self.signals = WorkerSignals()

    @pyqtSlot()
    def run(self):
        try:
            result = subprocess.run(self.command, check=True,
                                    capture_output=True, text=True)
            self.signals.finished.emit(result.stdout)
            m = re.search(r'saving in (.+)', result.stdout)
            if m:
                self.signals.path_extracted.emit(m.group(1))
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            self.signals.error.emit(str(getattr(e, 'stderr', e)))


class WorkerSignals(QObject):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)
    path_extracted = pyqtSignal(str)


COLORMAPS = {
    'hot':     [(0, 0, 0), (128, 0, 0), (255, 128, 0), (255, 255, 0), (255, 255, 255)],
    'viridis': [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37)],
    'inferno': [(0, 0, 4), (120, 28, 109), (238, 71, 41), (252, 177, 57), (252, 255, 164)],
    'grey':    [(0, 0, 0), (255, 255, 255)],
}


def make_colormap(name):
    colors = COLORMAPS.get(name, COLORMAPS['hot'])
    return pg.ColorMap(np.linspace(0, 1, len(colors)), colors)


class PgImageWidget(QWidget):
    """Image widget with autoscale, colormap, freeze, pupil/illum contours,
    ROI 2x2 packing, mask attenuation and crosshair."""

    def __init__(self, image, cmap='hot', parent=None):
        super().__init__(parent)
        self.frozen = False
        self.autoscale = True
        self.roi_enabled = False
        self.display_mode = "Linear"
        self.pupil_mask = None
        self.illum_mask = None
        self.roi_slices = None

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(2)

        ctrl1 = QHBoxLayout(); ctrl1.setSpacing(4)
        self.autoscale_cb = QCheckBox("Auto"); self.autoscale_cb.setChecked(True)
        ctrl1.addWidget(self.autoscale_cb)
        ctrl1.addWidget(QLabel("Min:"))
        self.min_spin = QDoubleSpinBox(); self.min_spin.setRange(-1e9, 1e9)
        self.min_spin.setDecimals(1); self.min_spin.setEnabled(False); self.min_spin.setFixedWidth(75)
        ctrl1.addWidget(self.min_spin)
        ctrl1.addWidget(QLabel("Max:"))
        self.max_spin = QDoubleSpinBox(); self.max_spin.setRange(-1e9, 1e9)
        self.max_spin.setDecimals(1); self.max_spin.setEnabled(False); self.max_spin.setFixedWidth(75)
        ctrl1.addWidget(self.max_spin)
        ctrl1.addStretch()
        self.pos_label = QLabel(""); self.pos_label.setStyleSheet("color:#aaaaaa; font-size:9px;")
        self.pos_label.setVisible(False); ctrl1.addWidget(self.pos_label)
        main_layout.addLayout(ctrl1)

        ctrl2 = QHBoxLayout(); ctrl2.setSpacing(4)
        self.cmap_combo = QComboBox()
        for n in COLORMAPS:
            self.cmap_combo.addItem(n)
        self.cmap_combo.setCurrentText(cmap); self.cmap_combo.setFixedWidth(70)
        ctrl2.addWidget(self.cmap_combo)
        self.scale_combo = QComboBox(); self.scale_combo.addItems(["Linear", "Sqrt", "Log"])
        self.scale_combo.setFixedWidth(70); ctrl2.addWidget(self.scale_combo)
        self.freeze_btn = QPushButton("Freeze"); self.freeze_btn.setCheckable(True)
        self.freeze_btn.setFixedWidth(60); ctrl2.addWidget(self.freeze_btn)
        self.stats_label = QLabel(""); self.stats_label.setStyleSheet("color:#aaaaaa; font-size:9px;")
        ctrl2.addWidget(self.stats_label); ctrl2.addStretch()
        main_layout.addLayout(ctrl2)

        ctrl3 = QHBoxLayout(); ctrl3.setSpacing(4)
        self.pup_cb = QCheckBox("Pup"); self.pup_cb.setEnabled(False)
        self.pup_cb.setStyleSheet("color: #ff6666;"); ctrl3.addWidget(self.pup_cb)
        self.illum_cb = QCheckBox("Illum"); self.illum_cb.setEnabled(False)
        self.illum_cb.setStyleSheet("color: #66ff88;"); ctrl3.addWidget(self.illum_cb)
        self.mask_att_cb = QCheckBox("Mask Att:"); ctrl3.addWidget(self.mask_att_cb)
        self.mask_att_spin = QDoubleSpinBox(); self.mask_att_spin.setRange(0.0, 1.0)
        self.mask_att_spin.setSingleStep(0.05); self.mask_att_spin.setDecimals(2)
        self.mask_att_spin.setValue(0.6); self.mask_att_spin.setFixedWidth(55)
        self.mask_att_spin.setEnabled(False); ctrl3.addWidget(self.mask_att_spin)
        self.roi_cb = QCheckBox("ROI"); self.roi_cb.setEnabled(False); ctrl3.addWidget(self.roi_cb)
        self.crosshair_cb = QCheckBox("Cross"); self.crosshair_cb.setStyleSheet("color: #ff6666;")
        ctrl3.addWidget(self.crosshair_cb); ctrl3.addStretch()
        main_layout.addLayout(ctrl3)

        self.gv = pg.GraphicsView(); self.gv.setBackground('#000000')
        main_layout.addWidget(self.gv)
        self.vb = pg.ViewBox(); self.vb.setAspectLocked(True)
        self.gv.setCentralItem(self.vb)
        self.img_item = pg.ImageItem(border=None)
        self.vb.addItem(self.img_item)
        self.img_item.setColorMap(make_colormap(cmap))

        self.pup_contour = pg.IsocurveItem(level=0.5, pen=pg.mkPen('#ff4444', width=2.5))
        self.pup_contour.setParentItem(self.img_item); self.pup_contour.setVisible(False)
        self.illum_contour = pg.IsocurveItem(level=0.5, pen=pg.mkPen('#44ff66', width=2.5))
        self.illum_contour.setParentItem(self.img_item); self.illum_contour.setVisible(False)

        self.hline = pg.InfiniteLine(angle=0, movable=False,
                                     pen=pg.mkPen('#ff4444', width=1, style=QtCore.Qt.DashLine))
        self.vline = pg.InfiniteLine(angle=90, movable=False,
                                     pen=pg.mkPen('#ff4444', width=1, style=QtCore.Qt.DashLine))
        self.vb.addItem(self.hline); self.vb.addItem(self.vline)
        self.hline.setVisible(False); self.vline.setVisible(False)
        self._mouse_proxy = pg.SignalProxy(self.gv.scene().sigMouseMoved,
                                           rateLimit=60, slot=self._mouse_moved)
        self.update_image(image)

        self.autoscale_cb.stateChanged.connect(self._toggle_autoscale)
        self.freeze_btn.toggled.connect(self._toggle_freeze)
        self.cmap_combo.currentTextChanged.connect(self._change_cmap)
        self.scale_combo.currentTextChanged.connect(self._scale_changed)
        self.pup_cb.stateChanged.connect(lambda c: self.pup_contour.setVisible(bool(c)))
        self.illum_cb.stateChanged.connect(lambda c: self.illum_contour.setVisible(bool(c)))
        self.mask_att_cb.stateChanged.connect(lambda c: self.mask_att_spin.setEnabled(bool(c)))
        self.roi_cb.stateChanged.connect(self._toggle_roi)
        self.crosshair_cb.stateChanged.connect(self._toggle_crosshair)

    def _toggle_autoscale(self, checked):
        self.autoscale = bool(checked)
        self.min_spin.setEnabled(not checked)
        self.max_spin.setEnabled(not checked)

    def _toggle_freeze(self, checked):
        self.frozen = checked
        self.freeze_btn.setText("Unfreeze" if checked else "Freeze")

    def _change_cmap(self, name):
        self.img_item.setColorMap(make_colormap(name))

    def _scale_changed(self, text):
        self.display_mode = text
        self.update_image(self.last_image)

    def _toggle_roi(self, checked):
        self.roi_enabled = bool(checked)
        self._refresh_contours()

    def _toggle_crosshair(self, checked):
        self.hline.setVisible(bool(checked)); self.vline.setVisible(bool(checked))
        self.pos_label.setVisible(bool(checked))
        if not checked:
            self.pos_label.setText("")

    def _mouse_moved(self, evt):
        pos = evt[0]
        if not self.crosshair_cb.isChecked():
            return
        if self.vb.sceneBoundingRect().contains(pos):
            mp = self.vb.mapSceneToView(pos)
            x, y = int(mp.x()), int(mp.y())
            self.hline.setPos(mp.y()); self.vline.setPos(mp.x())
            try:
                img = self.img_item.image
                if img is not None and 0 <= x < img.shape[0] and 0 <= y < img.shape[1]:
                    self.pos_label.setText(f"x={x}  y={y}  val={img[x, y]:.1f}")
                else:
                    self.pos_label.setText(f"x={x}  y={y}")
            except Exception:
                self.pos_label.setText(f"x={x}  y={y}")

    def _refresh_contours(self):
        if self.pupil_mask is not None:
            self.pup_contour.setData(self._display_data(self.pupil_mask).T)
        if self.illum_mask is not None:
            self.illum_contour.setData(self._display_data(self.illum_mask).T)

    def _compute_pupil_rois(self, pup_data, pad=2):
        mask = np.squeeze(pup_data) > 0.5
        yy, xx = np.where(mask)
        if len(xx) == 0:
            return None
        y_index, x_index = np.indices(mask.shape)
        xmid = 0.5 * (xx.min() + xx.max()); ymid = 0.5 * (yy.min() + yy.max())
        groups = [
            mask & (x_index < xmid) & (y_index < ymid),
            mask & (x_index >= xmid) & (y_index < ymid),
            mask & (x_index < xmid) & (y_index >= ymid),
            mask & (x_index >= xmid) & (y_index >= ymid),
        ]
        rois = []
        for g in groups:
            gy, gx = np.where(g)
            if len(gx) == 0:
                return None
            y0, y1 = gy.min(), gy.max() + 1
            x0, x1 = gx.min(), gx.max() + 1
            size = max(y1 - y0, x1 - x0) + 2 * pad
            cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
            y0 = max(0, cy - size // 2); x0 = max(0, cx - size // 2)
            y1 = min(mask.shape[0], y0 + size); x1 = min(mask.shape[1], x0 + size)
            y0 = max(0, y1 - size); x0 = max(0, x1 - size)
            rois.append((slice(y0, y1), slice(x0, x1)))
        return rois

    def _make_roi_image(self, data):
        if self.roi_slices is None:
            return data
        crops = [data[ys, xs] for ys, xs in self.roi_slices]
        h = max(c.shape[0] for c in crops); w = max(c.shape[1] for c in crops)
        out = np.zeros((2 * h, 2 * w), dtype=data.dtype)
        for crop, (y, x) in zip(crops, [(0, 0), (0, w), (h, 0), (h, w)]):
            out[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        return out

    def _display_data(self, data):
        if self.roi_enabled and self.roi_slices is not None:
            return self._make_roi_image(data)
        return data

    def set_pupil(self, pup_data):
        self.pupil_mask = np.squeeze(pup_data).astype(float)
        self.roi_slices = self._compute_pupil_rois(self.pupil_mask)
        if self.roi_slices is not None:
            self.roi_cb.setEnabled(True)
        self.pup_contour.setData(self._display_data(self.pupil_mask).T)
        self.pup_cb.setEnabled(True)

    def update_pupil(self, pup_data):
        """As set_pupil, only when the mask changed (the ROIs and contour cost)."""
        mask = np.squeeze(pup_data).astype(float)
        if self.pupil_mask is None or not np.array_equal(mask, self.pupil_mask):
            self.set_pupil(mask)

    def set_illum(self, illum_data):
        self.illum_mask = np.squeeze(illum_data).astype(float)
        self.illum_contour.setData(self._display_data(self.illum_mask).T)
        self.illum_cb.setEnabled(True)

    def update_illum(self, illum_data):
        """As set_illum, only when the mask changed."""
        mask = np.squeeze(illum_data).astype(float)
        if self.illum_mask is None or not np.array_equal(mask, self.illum_mask):
            self.set_illum(mask)

    def _apply_display_scale(self, image):
        if self.display_mode == "Sqrt":
            return np.sqrt(np.clip(image, 0, None))
        if self.display_mode == "Log":
            return np.log10(1.0 + np.clip(image, 0, None))   # negative values -> 0
        return image

    def update_image(self, image):
        if self.frozen:
            return
        self.last_image = image.copy()
        data_full = self._apply_display_scale(np.squeeze(image).astype(float))
        if self.mask_att_cb.isChecked() and self.pupil_mask is not None:
            att = self.mask_att_spin.value()
            outside = self.pupil_mask < 0.5
            data_full = data_full.copy()
            lo = data_full.min()
            data_full[outside] = lo + (data_full[outside] - lo) * (1.0 - att)
        data = self._display_data(data_full)
        if self.autoscale:
            vmin, vmax = data.min(), data.max()
            for s, v in ((self.min_spin, vmin), (self.max_spin, vmax)):
                s.blockSignals(True); s.setValue(v); s.blockSignals(False)
        else:
            vmin, vmax = self.min_spin.value(), self.max_spin.value()
        self.img_item.setImage(data.T, levels=(vmin, vmax), autoLevels=False)
        self.stats_label.setText(
            f"min={data.min():.1f} max={data.max():.1f} "
            f"mean={data.mean():.1f} std={data.std():.1f}")


class PgModesWidget(QWidget):
    """Bar plot of the reconstructed modes."""

    def __init__(self, n_modes=20, parent=None):
        super().__init__(parent)
        self.n_modes = n_modes
        self.autoscale = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(2)
        ctrl = QHBoxLayout(); ctrl.setSpacing(4)
        self.autoscale_cb = QCheckBox("Auto Y"); self.autoscale_cb.setChecked(True)
        ctrl.addWidget(self.autoscale_cb); ctrl.addWidget(QLabel("Y:"))
        self.yrange_spin = QDoubleSpinBox(); self.yrange_spin.setRange(1e-9, 1e9)
        self.yrange_spin.setValue(0.01); self.yrange_spin.setDecimals(4)
        self.yrange_spin.setSingleStep(0.001); self.yrange_spin.setEnabled(False)
        self.yrange_spin.setFixedWidth(80); ctrl.addWidget(self.yrange_spin); ctrl.addStretch()
        self.stats_label = QLabel(""); self.stats_label.setStyleSheet("color:#aaaaaa; font-size:9px;")
        ctrl.addWidget(self.stats_label)
        layout.addLayout(ctrl)
        self.gw = pg.GraphicsLayoutWidget(); self.gw.setBackground('#1e1e1e')
        layout.addWidget(self.gw)
        self.plot = self.gw.addPlot()
        self.plot.showGrid(x=False, y=True, alpha=0.3)
        self.plot.setLabel('left', 'Amplitude'); self.plot.setDefaultPadding(0.02)
        x = np.arange(n_modes)
        self.bars = pg.BarGraphItem(x=x, height=np.zeros(n_modes), width=0.7,
                                    brush=pg.mkBrush(74, 158, 255, 200), pen=pg.mkPen('#1e1e1e'))
        self.plot.addItem(self.bars)
        self.plot.addItem(pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen('#555555', width=1)))
        self.autoscale_cb.stateChanged.connect(self._toggle_autoscale)

    def _toggle_autoscale(self, checked):
        self.autoscale = bool(checked)
        self.yrange_spin.setEnabled(not checked)

    def update_modes(self, data):
        modes = np.squeeze(data).astype(float).flatten()
        n = min(len(modes), self.n_modes)
        y = modes[:n]
        self.bars.setOpts(x=np.arange(n), height=y)
        self.plot.setXRange(-0.5, n - 0.5, padding=0)
        if self.autoscale:
            ymax = np.abs(y).max() * 1.2 if np.abs(y).max() > 0 else 1.0
            self.plot.setYRange(-ymax, ymax)
            self.yrange_spin.blockSignals(True); self.yrange_spin.setValue(ymax)
            self.yrange_spin.blockSignals(False)
        else:
            self.plot.setYRange(-self.yrange_spin.value(), self.yrange_spin.value())
        self.stats_label.setText(f"rms={np.std(y):.4f}  max={np.abs(y).max():.4f}")

