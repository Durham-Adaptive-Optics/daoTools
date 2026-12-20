//! The viewer: the SHM list, the selected SHM (image, line, bars, table or value; ranges,
//! rotation, flips, averages, reference, trend / histogram strip; zoom, pan, cursor), the
//! toolbar and the refresh loop. The tabs are in tools_ui.rs. The same features as
//! daoShmViewerGpui (view.rs) and daoShmTui (app.rs).

use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use eframe::egui::{self, Align2, Color32, ColorImage, FontId, Pos2, Rect, RichText, Sense, Stroke, StrokeKind, TextureHandle, Ui};

use crate::cmap::{Scale, CMAPS};
use crate::dao::Dao;
use crate::plot;
use crate::shm::{npy_bytes, Frame, Part, Registry};
use crate::tools::{DaqConfig, Recording, Session, SnapFile};
use crate::tools_ui::{Action, LatData, Tab};

const TICK: Duration = Duration::from_millis(15); // the shortest wait between two redraws
const IDLE: Duration = Duration::from_millis(250); // the longest one (tabs, recording, rescans)
const SCAN: Duration = Duration::from_secs(1); // rescan of the directories
const HIST_LEN: usize = 600; // trend points
const FPS_STEPS: [f64; 6] = [2.0, 5.0, 10.0, 20.0, 30.0, 60.0];
const LIST_WIDTH: f32 = 360.0; // the name, then shape, type, rate and GPU columns
const WRITE_HINT: &str = "allow changes (as --write): set, randomise, edit, load and create SHMs; latency \
measurements, snapshots, DAQ and tmux actions";
const TABLE_ROWS: usize = 32; // the table window
const TABLE_COLS: usize = 16;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Mode {
    Auto,
    Image,
    Line,
    Bars,
    Table,
    Value,
}

impl Mode {
    fn next(self) -> Mode {
        match self {
            Mode::Auto => Mode::Image,
            Mode::Image => Mode::Line,
            Mode::Line => Mode::Bars,
            Mode::Bars => Mode::Table,
            Mode::Table => Mode::Value,
            Mode::Value => Mode::Auto,
        }
    }
    fn name(self) -> &'static str {
        match self {
            Mode::Auto => "auto",
            Mode::Image => "image",
            Mode::Line => "line",
            Mode::Bars => "bars",
            Mode::Table => "table",
            Mode::Value => "value",
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum RangeMode {
    MinMax,
    P999,
    P995,
    P99,
    Sym,
    Locked,
}

impl RangeMode {
    fn next(self) -> RangeMode {
        match self {
            RangeMode::MinMax => RangeMode::P999,
            RangeMode::P999 => RangeMode::P995,
            RangeMode::P995 => RangeMode::P99,
            RangeMode::P99 => RangeMode::Sym,
            RangeMode::Sym | RangeMode::Locked => RangeMode::MinMax,
        }
    }
    fn name(self) -> &'static str {
        match self {
            RangeMode::MinMax => "min-max",
            RangeMode::P999 => "99.9%",
            RangeMode::P995 => "99.5%",
            RangeMode::P99 => "99%",
            RangeMode::Sym => "±max",
            RangeMode::Locked => "locked",
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Strip {
    Off,
    Trend,
    Hist,
}

#[derive(Clone, Copy, PartialEq)]
pub enum Trend {
    Mean,
    Std,
    MinMax,
    Pixel,
    Frames,
}

impl Trend {
    fn next(self) -> Trend {
        match self {
            Trend::Mean => Trend::Std,
            Trend::Std => Trend::MinMax,
            Trend::MinMax => Trend::Pixel,
            Trend::Pixel => Trend::Frames,
            Trend::Frames => Trend::Mean,
        }
    }
    fn name(self) -> &'static str {
        match self {
            Trend::Mean => "mean",
            Trend::Std => "std",
            Trend::MinMax => "min / mean / max",
            Trend::Pixel => "cursor pixel",
            Trend::Frames => "frames per update (Δcnt0)",
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
pub enum Sort {
    Name,
    Rate,
    Size,
}

#[derive(Clone, Copy, Default)]
pub struct Stats {
    pub min: f64,
    pub max: f64,
    pub mean: f64,
    pub std: f64,
    pub nonfinite: usize,
    pub n: usize,
}

pub fn stats(d: &[f64]) -> Stats {
    let (mut mn, mut mx, mut s, mut s2, mut n, mut bad) = (f64::INFINITY, f64::NEG_INFINITY, 0.0, 0.0, 0usize, 0usize);
    for &v in d {
        if !v.is_finite() {
            bad += 1;
            continue;
        }
        mn = mn.min(v);
        mx = mx.max(v);
        s += v;
        s2 += v * v;
        n += 1;
    }
    if n == 0 {
        return Stats { nonfinite: bad, ..Default::default() };
    }
    let mean = s / n as f64;
    Stats { min: mn, max: mx, mean, std: (s2 / n as f64 - mean * mean).max(0.0).sqrt(), nonfinite: bad, n }
}

fn percentiles(d: &[f64], a: f64, b: f64) -> Option<(f64, f64)> {
    let step = (d.len() / 50_000).max(1);
    let mut s: Vec<f64> = d.iter().step_by(step).copied().filter(|v| v.is_finite()).collect();
    if s.is_empty() {
        return None;
    }
    s.sort_by(|x, y| x.partial_cmp(y).unwrap());
    let m = s.len() - 1;
    Some((s[(a * m as f64).floor() as usize], s[(b * m as f64).ceil() as usize]))
}

pub struct HistPoint {
    pub a: f64,
    pub b: f64,
    pub c: f64,
}

pub struct Viewer {
    pub reg: Registry,
    pub write: bool,
    pub snapdir: PathBuf,
    filter: String,
    sort: Sort,
    pub selected: Option<PathBuf>,
    pub frame: Option<Frame>,
    pub view: Vec<f64>, // the frame shown: averaged, minus the reference
    pub stats: Stats,
    notice: Option<String>,
    texture: Option<TextureHandle>,
    image_dirty: bool,
    mode: Mode,
    cmap: usize,
    reversed: bool,
    scale: Scale,
    range: RangeMode,
    locked: Option<(f64, f64)>,
    last_range: (f64, f64),
    rot: u8,
    flipx: bool,
    flipy: bool,
    slice: usize,
    part: Part,
    avg: usize,
    avg_buf: VecDeque<Vec<f64>>,
    avg_sum: Vec<f64>,
    reference: Option<Vec<f64>>,
    strip: Strip,
    trend: Trend,
    hist: VecDeque<HistPoint>,
    paused: bool,
    fps: f64,
    last_read: Instant,
    last_cnt0: Option<u64>,
    force: bool,
    shown: VecDeque<Instant>,
    // zoom (1: the whole image fits), the displayed pixel at the centre
    zoom: f32,
    center: Option<(f32, f32)>,
    table_off: (usize, usize), // first row, column of the table
    cut_tool: bool,               // drag on the image draws the line cut
    cut: Option<[(f32, f32); 2]>, // the line cut, displayed (y, x) of its ends
    xy_cuts: bool,                // the row and column profiles beside the image
    hover: Option<(usize, usize)>, // source (row, col)
    pub cursor: Option<(usize, usize)>, // source (row, col), picked by a click
    edit_cell: Option<(usize, usize)>,  // the table cell being edited (double-click)
    edit_text: String,
    edit_focus: bool, // give the cell's field the keyboard focus (once, when it opens)
    last_scan: Instant,
    // tabs and tools (tools_ui.rs)
    pub tab: Tab,
    pub message: String,
    pub confirm: Option<(String, Action)>,
    pub dao: Option<Result<Dao, String>>,
    pub rec: Option<Arc<Mutex<Recording>>>,
    pub rec_n: String,
    pub rec_file: String,
    pub lat_a: Option<PathBuf>,
    pub lat_b: Option<PathBuf>,
    pub lat_n: String,
    pub lat_sessions: Vec<String>,
    pub lat_sel: usize,
    pub lat_data: Option<LatData>,
    pub last_lat: Instant,
    pub snaps: Vec<SnapFile>,
    pub snap_sel: usize,
    pub snap_name: String,
    pub snap_result: Arc<Mutex<Option<String>>>,
    pub snap_busy: Option<String>,
    pub last_snaps: Instant,
    pub sessions: Vec<Session>,
    pub tmux_sel: usize,
    pub tmux_text: String,
    pub last_tmux: Instant,
    pub daq: DaqConfig,
    pub daq_sel: usize,
    pub daq_field: usize,
    pub daq_value: String,
    pub daq_root: String,
    pub daq_file: String,
    pub daq_io: String,
    pub daq_state: Arc<Mutex<(Option<String>, String)>>,
    pub daq_polling: bool,
    /// the System tab: libdaoSysInfo, loaded when the tab is first shown
    pub sys: crate::sysinfo::Monitor,
    pub w_value: String,
    pub w_random: String,
    pub w_npy: String,
    pub w_create: String,
    pub info: Vec<(String, String)>,
    pub sems: Option<Vec<(usize, Vec<(i32, String)>)>>,
    pub nsem: usize,
    pub last_info: Instant,
}

pub fn base(p: &std::path::Path) -> String {
    p.file_name().map(|n| n.to_string_lossy().trim_end_matches(".im.shm").to_string()).unwrap_or_default()
}

/// A toolbar button, highlighted when `on`.
pub fn toggle(ui: &mut Ui, label: impl Into<String>, on: bool) -> egui::Response {
    ui.add(egui::Button::new(RichText::new(label.into()).small()).selected(on))
}

pub fn small(ui: &mut Ui, label: impl Into<String>) -> egui::Response {
    ui.add(egui::Button::new(RichText::new(label.into()).small()))
}

impl Viewer {
    pub fn new(a: crate::Args) -> Self {
        let reg = Registry::new(a.dirs);
        let selected = a.select.and_then(|s| {
            reg.files
                .iter()
                .find(|f| base(&f.path) == s.trim_end_matches(".im.shm") || f.path.to_string_lossy() == s)
                .or_else(|| reg.files.iter().find(|f| f.path.to_string_lossy().contains(&s)))
                .map(|f| f.path.clone())
        });
        let long_ago = Instant::now() - Duration::from_secs(10);
        let daq_root = std::env::var("DAODATA").unwrap_or_default();
        let cwd = std::env::current_dir().map(|d| d.display().to_string()).unwrap_or_else(|_| ".".into());
        Viewer {
            reg,
            write: a.write,
            snapdir: a.snapdir,
            filter: String::new(),
            sort: Sort::Name,
            selected,
            frame: None,
            view: Vec::new(),
            stats: Stats::default(),
            notice: None,
            texture: None,
            image_dirty: false,
            mode: Mode::Auto,
            cmap: 0,
            reversed: false,
            scale: Scale::Lin,
            range: RangeMode::MinMax,
            locked: None,
            last_range: (0.0, 1.0),
            rot: 0,
            flipx: false,
            flipy: false,
            slice: 0,
            part: Part::Abs,
            avg: 1,
            avg_buf: VecDeque::new(),
            avg_sum: Vec::new(),
            reference: None,
            strip: Strip::Off,
            trend: Trend::Mean,
            hist: VecDeque::new(),
            paused: false,
            fps: a.fps,
            last_read: long_ago,
            last_cnt0: None,
            force: true,
            shown: VecDeque::new(),
            zoom: 1.0,
            center: None,
            table_off: (0, 0),
            cut_tool: false,
            cut: None,
            xy_cuts: false,
            hover: None,
            cursor: None,
            edit_cell: None,
            edit_text: String::new(),
            edit_focus: false,
            last_scan: Instant::now(),
            tab: Tab::Meta,
            message: String::new(),
            confirm: None,
            dao: None,
            rec: None,
            rec_n: "100".into(),
            rec_file: String::new(),
            lat_a: None,
            lat_b: None,
            lat_n: "100".into(),
            lat_sessions: Vec::new(),
            lat_sel: 0,
            lat_data: None,
            last_lat: long_ago,
            snaps: Vec::new(),
            snap_sel: 0,
            snap_name: String::new(),
            snap_result: Arc::new(Mutex::new(None)),
            snap_busy: None,
            last_snaps: long_ago,
            sessions: Vec::new(),
            tmux_sel: 0,
            tmux_text: String::new(),
            last_tmux: long_ago,
            daq: DaqConfig { root: daq_root.clone(), sources: Vec::new() },
            daq_sel: 0,
            daq_field: 0,
            daq_value: String::new(),
            daq_root,
            daq_file: String::new(),
            daq_io: format!("{cwd}/daq.yaml"),
            daq_state: Arc::new(Mutex::new((None, String::new()))),
            daq_polling: false,
            sys: crate::sysinfo::Monitor::default(),
            w_value: "0".into(),
            w_random: "0 1".into(),
            w_npy: String::new(),
            w_create: String::new(),
            info: Vec::new(),
            sems: None,
            nsem: 0,
            last_info: long_ago,
        }
    }

    pub fn say(&mut self, m: impl Into<String>) {
        self.message = m.into();
    }

    /// The SHMs of the list: every word of the filter in the path, sorted.
    pub fn visible(&self) -> Vec<PathBuf> {
        let filter = self.filter.to_lowercase();
        let terms: Vec<&str> = filter.split_whitespace().collect();
        let mut v: Vec<&crate::shm::ShmFile> = self
            .reg
            .files
            .iter()
            .filter(|f| {
                let p = f.path.to_string_lossy().to_lowercase();
                terms.iter().all(|t| p.contains(t))
            })
            .collect();
        match self.sort {
            Sort::Name => {}
            Sort::Rate => v.sort_by(|a, b| b.rate.partial_cmp(&a.rate).unwrap_or(std::cmp::Ordering::Equal)),
            Sort::Size => v.sort_by(|a, b| b.nelement.cmp(&a.nelement)),
        }
        v.into_iter().map(|f| f.path.clone()).collect()
    }

    // ------------------------------------------------------------- the loop
    fn tick(&mut self) {
        self.tools_tick();
        if self.last_scan.elapsed() >= SCAN {
            self.reg.scan();
            self.last_scan = Instant::now();
        }
        let Some(path) = self.selected.clone() else {
            return;
        };
        let Some(f) = self.reg.get(&path) else {
            if self.notice.is_none() {
                self.notice = Some("the SHM is gone: waiting for it to come back".into());
                self.force = true;
            }
            return;
        };
        if (self.tab == Tab::Meta || self.tab == Tab::Sems) && self.last_info.elapsed() >= SCAN {
            self.info = f.meta();
            self.sems = f.sem_users();
            self.nsem = f.nsem;
            self.last_info = Instant::now();
        }
        if !f.readable {
            self.notice = Some("this SHM cannot be read (unknown type, or its shape does not match its size)".into());
            return;
        }
        if (self.paused && !self.force) || (!self.force && self.last_read.elapsed().as_secs_f64() < 1.0 / self.fps) {
            return;
        }
        let c = f.cnt0();
        if !self.force && Some(c) == self.last_cnt0 {
            self.last_read = Instant::now(); // nothing new: look again in one period, not at every redraw
            return;
        }
        if let Some(fr) = f.read_frame(self.slice, self.part) {
            let dcnt = self.last_cnt0.map(|l| fr.cnt0.saturating_sub(l) as f64).unwrap_or(0.0);
            self.last_cnt0 = Some(fr.cnt0);
            self.notice = None;
            let reshaped =
                self.frame.as_ref().map(|o| o.rows != fr.rows || o.cols != fr.cols || o.dtype != fr.dtype).unwrap_or(true);
            if reshaped {
                self.avg_buf.clear();
                self.avg_sum.clear();
                if self.reference.as_ref().map(|r| r.len() != fr.data.len()).unwrap_or(false) {
                    self.reference = None;
                }
            }
            self.frame = Some(fr);
            self.process();
            self.push_hist(dcnt);
            let now = Instant::now();
            self.shown.push_back(now);
            while self.shown.front().map(|t| now.duration_since(*t) > Duration::from_secs(2)).unwrap_or(false) {
                self.shown.pop_front();
            }
            self.image_dirty = true;
        }
        self.last_read = Instant::now();
        self.force = false;
    }

    /// average, minus the reference, statistics
    fn process(&mut self) {
        let Some(fr) = &self.frame else {
            return;
        };
        let n = fr.data.len();
        let mut cur: Vec<f64> = if self.avg > 1 {
            if self.avg_sum.len() != n {
                self.avg_sum = vec![0.0; n];
                self.avg_buf.clear();
            }
            for (s, v) in self.avg_sum.iter_mut().zip(&fr.data) {
                *s += v;
            }
            self.avg_buf.push_back(fr.data.clone());
            while self.avg_buf.len() > self.avg {
                if let Some(old) = self.avg_buf.pop_front() {
                    for (s, v) in self.avg_sum.iter_mut().zip(&old) {
                        *s -= v;
                    }
                }
            }
            let k = 1.0 / self.avg_buf.len() as f64;
            self.avg_sum.iter().map(|s| s * k).collect()
        } else {
            fr.data.clone()
        };
        if let Some(r) = &self.reference {
            if r.len() == n {
                for (c, rv) in cur.iter_mut().zip(r) {
                    *c -= rv;
                }
            }
        }
        self.stats = stats(&cur);
        self.view = cur;
    }

    fn push_hist(&mut self, dcnt: f64) {
        let st = self.stats;
        let (a, b, c) = match self.trend {
            Trend::Mean => (st.mean, f64::NAN, f64::NAN),
            Trend::Std => (st.std, f64::NAN, f64::NAN),
            Trend::MinMax => (st.min, st.mean, st.max),
            Trend::Pixel => (self.cursor_value().unwrap_or(f64::NAN), f64::NAN, f64::NAN),
            Trend::Frames => (dcnt, f64::NAN, f64::NAN),
        };
        let a = if self.effective_mode() == Mode::Value && self.trend != Trend::Frames {
            self.view.first().copied().unwrap_or(f64::NAN)
        } else {
            a
        };
        self.hist.push_back(HistPoint { a, b, c });
        while self.hist.len() > HIST_LEN {
            self.hist.pop_front();
        }
    }

    /// the display range
    fn range(&mut self) -> (f64, f64) {
        let st = self.stats;
        let (mut lo, mut hi) = match self.range {
            RangeMode::Locked => self.locked.unwrap_or((st.min, st.max)),
            RangeMode::P999 => percentiles(&self.view, 0.0005, 0.9995).unwrap_or((st.min, st.max)),
            RangeMode::P995 => percentiles(&self.view, 0.0025, 0.9975).unwrap_or((st.min, st.max)),
            RangeMode::P99 => percentiles(&self.view, 0.005, 0.995).unwrap_or((st.min, st.max)),
            RangeMode::Sym => {
                let m = st.min.abs().max(st.max.abs());
                (-m, m)
            }
            RangeMode::MinMax => (st.min, st.max),
        };
        if !lo.is_finite() || !hi.is_finite() {
            lo = 0.0;
            hi = 1.0;
        }
        if hi - lo <= 1e-5 * lo.abs().max(hi.abs()) {
            // flat frame: one colour, not its noise stretched
            let c = (lo + hi) / 2.0;
            let w = if c != 0.0 { c.abs() * 0.01 } else { 0.5 };
            lo = c - w;
            hi = c + w;
        }
        self.last_range = (lo, hi);
        (lo, hi)
    }

    // ------------------------------------------------------------- geometry
    fn src_dims(&self) -> (usize, usize) {
        self.frame.as_ref().map(|f| (f.rows, f.cols)).unwrap_or((0, 0))
    }

    /// displayed (rows, cols), after rotation
    fn disp_dims(&self) -> (usize, usize) {
        let (r, c) = self.src_dims();
        if self.rot % 2 == 1 {
            (c, r)
        } else {
            (r, c)
        }
    }

    /// displayed (y, x) -> source (r, c)
    fn to_src(&self, y: usize, x: usize) -> (usize, usize) {
        let (rows, cols) = self.src_dims();
        let (h, w) = self.disp_dims();
        let x = if self.flipx { w - 1 - x } else { x };
        let y = if self.flipy { h - 1 - y } else { y };
        match self.rot % 4 {
            0 => (y, x),
            1 => (rows - 1 - x, y),
            2 => (rows - 1 - y, cols - 1 - x),
            _ => (x, cols - 1 - y),
        }
    }

    /// source (r, c) -> displayed (y, x): the inverse of to_src
    fn to_disp(&self, r: usize, c: usize) -> (usize, usize) {
        let (rows, cols) = self.src_dims();
        let (h, w) = self.disp_dims();
        let (y, x) = match self.rot % 4 {
            0 => (r, c),
            1 => (c, rows - 1 - r),
            2 => (rows - 1 - r, cols - 1 - c),
            _ => (cols - 1 - c, r),
        };
        (if self.flipy { h - 1 - y } else { y }, if self.flipx { w - 1 - x } else { x })
    }

    fn effective_mode(&self) -> Mode {
        if self.mode != Mode::Auto {
            return self.mode;
        }
        let (r, c) = self.src_dims();
        if self.view.len() == 1 {
            Mode::Value
        } else if r == 1 || c == 1 {
            Mode::Line
        } else {
            Mode::Image
        }
    }

    pub fn value_at_src(&self, r: usize, c: usize) -> Option<f64> {
        let (rows, cols) = self.src_dims();
        (r < rows && c < cols).then(|| self.view.get(r * cols + c).copied()).flatten()
    }

    pub fn cursor_value(&self) -> Option<f64> {
        let (r, c) = self.cursor?;
        self.value_at_src(r, c)
    }

    // ------------------------------------------------------------- the image
    /// The view through the colour map, rotated and flipped, one texel per SHM pixel (the
    /// GPU magnifies it without smoothing).
    fn update_texture(&mut self, ctx: &egui::Context) {
        if !self.image_dirty {
            return;
        }
        self.image_dirty = false;
        if self.effective_mode() != Mode::Image || self.frame.is_none() {
            return;
        }
        let (h, w) = self.disp_dims();
        if h == 0 || w == 0 {
            return;
        }
        let table = CMAPS[self.cmap].table(self.reversed);
        let (lo, hi) = self.range();
        let span = hi - lo;
        let cols = self.src_dims().1;
        let mut px = Vec::with_capacity(w * h);
        for y in 0..h {
            for x in 0..w {
                let (r, c) = self.to_src(y, x);
                let v = self.view[r * cols + c];
                px.push(if v.is_finite() {
                    let t = ((v - lo) / span).clamp(0.0, 1.0);
                    let (cr, cg, cb) = table[(self.scale.apply(t) * 255.0).round() as usize];
                    Color32::from_rgb(cr, cg, cb)
                } else {
                    Color32::from_rgb(255, 0, 255) // NaN / inf: magenta
                });
            }
        }
        let img = ColorImage::new([w, h], px);
        let opts = egui::TextureOptions {
            magnification: egui::TextureFilter::Nearest,
            minification: egui::TextureFilter::Linear,
            ..Default::default()
        };
        match &mut self.texture {
            Some(t) => t.set(img, opts),
            None => self.texture = Some(ctx.load_texture("shm", img, opts)),
        }
    }

    pub fn select(&mut self, path: Option<PathBuf>) {
        if self.selected != path {
            self.table_off = (0, 0);
            self.cut = None;
            self.zoom = 1.0;
            self.center = None;
            self.slice = 0;
            self.cursor = None;
            self.hover = None;
            self.avg_buf.clear();
            self.avg_sum.clear();
            self.reference = None;
            self.hist.clear();
            self.mode = Mode::Auto; // each SHM in the view that suits it
            if self.range == RangeMode::Locked {
                self.range = RangeMode::MinMax;
            }
            self.last_info = Instant::now() - Duration::from_secs(10);
        }
        self.selected = path;
        self.frame = None;
        self.view.clear();
        self.last_cnt0 = None;
        self.notice = None;
        self.force = true;
    }

    /// redraw with new settings (re-read the frame when `reread`)
    fn redraw(&mut self, reread: bool) {
        if reread {
            self.avg_buf.clear();
            self.avg_sum.clear();
            self.force = true;
        } else {
            self.process();
            self.image_dirty = true;
        }
    }

    // ------------------------------------------------------------- zoom, pan, cursor
    /// The screen rectangle of the whole (displayed) image in `area`, and screen pixels per pixel.
    fn image_rect(&self, area: Rect) -> (Rect, f32) {
        let (h, w) = self.disp_dims();
        let s = (area.width() / w as f32).min(area.height() / h as f32) * self.zoom;
        let (cx0, cy0) = self.center.unwrap_or((w as f32 / 2.0, h as f32 / 2.0));
        let origin = area.center() - egui::vec2(cx0 * s, cy0 * s);
        (Rect::from_min_size(origin, egui::vec2(w as f32 * s, h as f32 * s)), s)
    }

    /// The displayed (y, x) under a screen position, as floats.
    fn disp_float(&self, area: Rect, pos: Pos2) -> (f32, f32) {
        let (r, s) = self.image_rect(area);
        ((pos.y - r.top()) / s, (pos.x - r.left()) / s)
    }

    /// The source pixel under a screen position, if on the image.
    fn pixel_at(&self, area: Rect, pos: Pos2) -> Option<(usize, usize)> {
        let (h, w) = self.disp_dims();
        let (y, x) = self.disp_float(area, pos);
        (x >= 0.0 && y >= 0.0 && (x as usize) < w && (y as usize) < h).then(|| self.to_src(y as usize, x as usize))
    }

    /// The displayed (y, x) under a screen position, clamped to the image.
    fn disp_at(&self, area: Rect, pos: Pos2) -> (f32, f32) {
        let (h, w) = self.disp_dims();
        let (y, x) = self.disp_float(area, pos);
        (y.clamp(0.0, h as f32 - 1e-3), x.clamp(0.0, w as f32 - 1e-3))
    }

    /// Zoom by `factor` around the screen position `at` (the point under it stays there).
    fn zoom_at(&mut self, area: Rect, at: Pos2, factor: f32) {
        let (r, s) = self.image_rect(area);
        let p = ((at.x - r.left()) / s, (at.y - r.top()) / s);
        let new_zoom = (self.zoom * factor).clamp(0.5, 256.0);
        let s2 = s / self.zoom * new_zoom;
        let o = at - egui::vec2(p.0 * s2, p.1 * s2);
        self.center = Some(((area.center().x - o.x) / s2, (area.center().y - o.y) / s2));
        self.zoom = new_zoom;
    }

    fn fit(&mut self) {
        self.zoom = 1.0;
        self.center = None;
    }

    fn save_npy(&mut self) {
        let Some(f) = &self.frame else {
            return self.say("no frame to save");
        };
        let name = self.selected.as_ref().map(|p| base(p)).unwrap_or_else(|| "shm".into());
        let file = format!("{}_{}.npy", name, f.cnt0);
        let cwd = std::env::current_dir().map(|d| d.display().to_string()).unwrap_or_default();
        match std::fs::write(&file, npy_bytes(f)) {
            Ok(_) => self.say(format!("saved {cwd}/{file}")),
            Err(e) => self.say(format!("cannot save {file}: {e}")),
        }
    }

    // ----------------------------------------------------------------- the panels
    fn file_list(&mut self, ui: &mut Ui) {
        ui.add(egui::TextEdit::singleline(&mut self.filter).hint_text("filter (words, all must match)").desired_width(f32::INFINITY));
        let visible = self.visible();
        ui.horizontal(|ui| {
            ui.label(RichText::new(format!("{} SHMs, sort:", visible.len())).small().weak());
            let name = match self.sort {
                Sort::Name => "name",
                Sort::Rate => "rate",
                Sort::Size => "size",
            };
            if small(ui, name).clicked() {
                self.sort = match self.sort {
                    Sort::Name => Sort::Rate,
                    Sort::Rate => Sort::Size,
                    Sort::Size => Sort::Name,
                };
            }
        });
        let mut clicked = None;
        egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| {
            for p in &visible {
                let Some(f) = self.reg.get(p) else { continue };
                let shape = f.shape.iter().map(|s| s.to_string()).collect::<Vec<_>>().join("x");
                let dtype = f.dtype.map(|d| d.name()).unwrap_or("?");
                let rate = format!("{:.0} Hz", f.rate);
                let sel = self.selected.as_ref() == Some(&f.path);
                // one row: the name (clipped) on the left, then columns: shape, type, rate, GPU
                let (row, r) = ui.allocate_exact_size(egui::vec2(ui.available_width(), 18.0), Sense::click());
                let v = ui.visuals();
                if sel {
                    ui.painter().rect_filled(row, 2.0, v.selection.bg_fill);
                } else if r.hovered() {
                    ui.painter().rect_filled(row, 2.0, v.widgets.hovered.weak_bg_fill);
                }
                let font = FontId::proportional(11.0);
                let weak = v.weak_text_color();
                let right = row.right() - 4.0;
                let y = row.center().y;
                if f.gpu {
                    ui.painter().text(Pos2::new(right, y), Align2::RIGHT_CENTER, "GPU", font.clone(), weak);
                }
                ui.painter().text(Pos2::new(right - LIST_GPU_W, y), Align2::RIGHT_CENTER, rate, font.clone(), weak);
                let type_x = right - LIST_GPU_W - LIST_RATE_W - LIST_TYPE_W;
                ui.painter().text(Pos2::new(type_x, y), Align2::LEFT_CENTER, dtype, font.clone(), weak);
                let shape_right = type_x - 6.0;
                ui.painter().text(Pos2::new(shape_right, y), Align2::RIGHT_CENTER, shape, font.clone(), weak);
                let name_clip = Rect::from_min_max(row.min, Pos2::new(shape_right - LIST_SHAPE_W - 4.0, row.max.y));
                let color = if sel { v.selection.stroke.color } else { v.text_color() };
                ui.painter().with_clip_rect(name_clip).text(row.left_center() + egui::vec2(4.0, 0.0), Align2::LEFT_CENTER, base(&f.path), font, color);
                let r = r.on_hover_text(f.path.display().to_string());
                if r.clicked() {
                    clicked = Some(f.path.clone());
                }
            }
        });
        if let Some(p) = clicked {
            self.select(Some(p));
        }
    }

    fn toolbar(&mut self, ui: &mut Ui) {
        let depth = self.frame.as_ref().map(|f| f.depth).unwrap_or(0);
        let complex = self.frame.as_ref().map(|f| f.dtype.is_complex()).unwrap_or(false);
        let image = self.effective_mode() == Mode::Image;
        ui.horizontal_wrapped(|ui| {
            self.write_box(ui, "write");
            ui.separator();
            if small(ui, format!("view: {}", self.mode.name())).clicked() {
                self.mode = self.mode.next();
                self.redraw(false);
            }
            if small(ui, CMAPS[self.cmap].name()).clicked() {
                self.cmap = (self.cmap + 1) % CMAPS.len();
                self.redraw(false);
            }
            if small(ui, if self.reversed { "reversed" } else { "normal" }).clicked() {
                self.reversed = !self.reversed;
                self.redraw(false);
            }
            if small(ui, format!("scale: {}", self.scale.name())).clicked() {
                self.scale = self.scale.next();
                self.redraw(false);
            }
            if small(ui, format!("range: {}", self.range.name())).clicked() {
                self.range = self.range.next();
                self.redraw(false);
            }
            let locked = self.range == RangeMode::Locked;
            if toggle(ui, if locked { "unlock" } else { "lock range" }, locked).clicked() {
                if locked {
                    self.range = RangeMode::MinMax;
                } else {
                    self.locked = Some(self.last_range);
                    self.range = RangeMode::Locked;
                }
                self.redraw(false);
            }
            if image {
                if small(ui, format!("rot {}°", self.rot as u32 * 90)).clicked() {
                    self.rot = (self.rot + 1) % 4;
                    self.cut = None;
                    self.center = None;
                    self.redraw(false);
                }
                if toggle(ui, "flip x", self.flipx).clicked() {
                    self.flipx = !self.flipx;
                    self.cut = None;
                    self.redraw(false);
                }
                if toggle(ui, "flip y", self.flipy).clicked() {
                    self.flipy = !self.flipy;
                    self.cut = None;
                    self.redraw(false);
                }
                if small(ui, format!("fit (×{:.1})", self.zoom)).clicked() {
                    self.fit();
                }
                if toggle(ui, "line cut", self.cut_tool).clicked() {
                    self.cut_tool = !self.cut_tool;
                    let m = if self.cut_tool { "line cut: drag on the image from one end to the other" } else { "" };
                    self.say(m);
                }
                if self.cut.is_some() && small(ui, "clear cut").clicked() {
                    self.cut = None;
                }
                if toggle(ui, "x/y cuts", self.xy_cuts).clicked() {
                    self.xy_cuts = !self.xy_cuts;
                }
            }
            if toggle(ui, format!("avg {}", self.avg), self.avg > 1).clicked() {
                self.avg = match self.avg {
                    1 => 4,
                    4 => 16,
                    16 => 64,
                    _ => 1,
                };
                self.avg_buf.clear();
                self.avg_sum.clear();
                let m = format!("average of the last {} frames shown", self.avg);
                self.say(m);
            }
            let has_ref = self.reference.is_some();
            if toggle(ui, if has_ref { "− reference" } else { "reference" }, has_ref).clicked() {
                if has_ref {
                    self.reference = None;
                    self.say("reference cleared");
                } else if let Some(f) = &self.frame {
                    self.reference = Some(f.data.clone());
                    self.say("frame − reference shown (click again: clear)");
                }
                self.redraw(false);
            }
            let strip = match self.strip {
                Strip::Off => "strip: off",
                Strip::Trend => "strip: trend",
                Strip::Hist => "strip: histogram",
            };
            if small(ui, strip).clicked() {
                self.strip = match self.strip {
                    Strip::Off => Strip::Trend,
                    Strip::Trend => Strip::Hist,
                    Strip::Hist => Strip::Off,
                };
            }
            if self.strip == Strip::Trend && small(ui, self.trend.name()).clicked() {
                self.trend = self.trend.next();
                self.hist.clear();
            }
            if depth > 0 {
                if small(ui, "←").clicked() && self.slice > 0 {
                    self.slice -= 1;
                    self.redraw(true);
                }
                ui.label(RichText::new(format!("slice {}/{}", self.slice + 1, depth)).small());
                if small(ui, "→").clicked() && self.slice + 1 < depth {
                    self.slice += 1;
                    self.redraw(true);
                }
            }
            if complex && small(ui, format!("part: {}", self.part.name())).clicked() {
                self.part = self.part.next();
                self.redraw(true);
            }
            if toggle(ui, if self.paused { "paused" } else { "pause" }, self.paused).clicked() {
                self.paused = !self.paused;
                self.force = !self.paused;
            }
            if small(ui, format!("≤{} fps", self.fps)).clicked() {
                let i = FPS_STEPS.iter().position(|f| *f >= self.fps).unwrap_or(0);
                self.fps = FPS_STEPS[(i + 1) % FPS_STEPS.len()];
            }
            if small(ui, "save .npy").clicked() {
                self.save_npy();
            }
        });
    }

    /// The box that allows the writes while it runs, as --write (toolbar and Write tab).
    pub fn write_box(&mut self, ui: &mut Ui, label: &str) {
        let text = RichText::new(label).small();
        let text = if self.write { text.color(ui.visuals().warn_fg_color).strong() } else { text };
        if ui.checkbox(&mut self.write, text).on_hover_text(WRITE_HINT).changed() {
            self.say(if self.write { "writes allowed" } else { "read-only" });
            ui.ctx().send_viewport_cmd(egui::ViewportCommand::Title(crate::title(self.write).into()));
        }
    }

    fn display(&mut self, ui: &mut Ui) {
        self.toolbar(ui);
        let range = self.range();
        let mode = self.effective_mode();
        self.update_texture(ui.ctx());
        let visuals = ui.visuals().clone();
        let (muted, border, fg) = (visuals.weak_text_color(), visuals.widgets.noninteractive.bg_stroke.color, visuals.text_color());

        // the status line, the strip and the line cut's panel take the bottom
        let status = self.status_text(range);
        let cut = if mode == Mode::Image { self.cut_profile() } else { None };
        let avail = ui.available_rect_before_wrap();
        let mut bottom = avail.bottom() - 18.0;
        let strip_rect = (self.strip != Strip::Off).then(|| {
            let r = Rect::from_min_max(Pos2::new(avail.left() + 4.0, bottom - 110.0), Pos2::new(avail.right() - 4.0, bottom - 4.0));
            bottom -= 112.0;
            r
        });
        let cut_rect = cut.as_ref().map(|_| {
            let r = Rect::from_min_max(Pos2::new(avail.left() + 4.0, bottom - 130.0), Pos2::new(avail.right() - 4.0, bottom - 4.0));
            bottom -= 132.0;
            r
        });
        let body = Rect::from_min_max(avail.min + egui::vec2(4.0, 4.0), Pos2::new(avail.right() - 4.0, bottom - 4.0));
        let painter = ui.painter_at(avail);

        if let Some(n) = self.notice.clone() {
            painter.text(body.center(), Align2::CENTER_CENTER, n, FontId::proportional(14.0), muted);
        } else if self.frame.is_none() {
            let m = if self.selected.is_some() { "no data" } else { "select a shared memory" };
            painter.text(body.center(), Align2::CENTER_CENTER, m, FontId::proportional(14.0), muted);
        } else if body.height() > 20.0 {
            match mode {
                Mode::Image => self.image_area(ui, body, border, muted, fg),
                Mode::Line => {
                    plot::frame(&painter, body, border);
                    plot::line(&painter.with_clip_rect(body), body, &self.view, range, plot::BLUE);
                }
                Mode::Bars => {
                    plot::frame(&painter, body, border);
                    plot::bars(&painter.with_clip_rect(body), body, &self.view, range, plot::BLUE);
                }
                Mode::Table => {
                    let mut child = ui.new_child(egui::UiBuilder::new().max_rect(body));
                    self.table(&mut child, muted);
                }
                Mode::Value | Mode::Auto => {
                    let v = self.view.first().copied().unwrap_or(f64::NAN);
                    painter.text(body.center(), Align2::CENTER_CENTER, fmt_value(v), FontId::proportional(64.0), fg);
                    let name = self.selected.as_ref().map(|p| base(p)).unwrap_or_default();
                    painter.text(body.center() + egui::vec2(0.0, 48.0), Align2::CENTER_TOP, name, FontId::proportional(14.0), muted);
                }
            }
        }
        if let (Some(r), Some((vals, len))) = (cut_rect, cut) {
            self.cut_panel(&painter, r, &vals, len, border, muted);
        }
        if let Some(r) = strip_rect {
            plot::frame(&painter, r, border);
            let p = painter.with_clip_rect(r);
            match self.strip {
                Strip::Trend => plot::trend(&p, r, &self.hist, fg),
                Strip::Hist => plot::histogram(&p, r, &self.view, range, plot::BLUE),
                Strip::Off => {}
            }
        }
        painter.text(Pos2::new(avail.left() + 6.0, avail.bottom() - 2.0), Align2::LEFT_BOTTOM, status, FontId::proportional(11.0), muted);
        ui.allocate_rect(avail, Sense::hover());
    }

    fn status_text(&self, range: (f64, f64)) -> String {
        let Some(f) = &self.frame else {
            return String::new();
        };
        let st = self.stats;
        let fps = self.shown.len() as f64 / 2.0;
        let under = self
            .hover
            .or(self.cursor)
            .and_then(|(r, c)| self.value_at_src(r, c).map(|v| format!("  [{r}, {c}] = {}", fmt_value(v))))
            .unwrap_or_default();
        let bad = if st.nonfinite > 0 { format!("  {} non-finite", st.nonfinite) } else { String::new() };
        format!(
            "{}  {}  cnt0 {}  {:.0} fps  min {} max {} mean {} std {}  range [{}, {}]{bad}{under}",
            f.shape.iter().map(|s| s.to_string()).collect::<Vec<_>>().join("x"),
            f.dtype.name(),
            f.cnt0,
            fps,
            fmt_value(st.min),
            fmt_value(st.max),
            fmt_value(st.mean),
            fmt_value(st.std),
            fmt_value(range.0),
            fmt_value(range.1)
        )
    }

    /// The values as a table: a window of TABLE_ROWS x TABLE_COLS cells, moved by the arrows.
    fn table(&mut self, ui: &mut Ui, muted: Color32) {
        let (rows, cols) = self.src_dims();
        let (r0, c0) = (self.table_off.0.min(rows.saturating_sub(1)), self.table_off.1.min(cols.saturating_sub(1)));
        let (r1, c1) = ((r0 + TABLE_ROWS).min(rows), (c0 + TABLE_COLS).min(cols));
        let mut step = None;
        ui.horizontal(|ui| {
            for (label, dr, dc) in [("↑", -1, 0), ("↓", 1, 0), ("←", 0, -1), ("→", 0, 1)] {
                if small(ui, label).clicked() {
                    step = Some((dr, dc));
                }
            }
            ui.label(
                RichText::new(format!(
                    "rows {r0}-{} of {rows}, columns {c0}-{} of {cols}",
                    r1.saturating_sub(1),
                    c1.saturating_sub(1)
                ))
                .small()
                .color(muted),
            );
        });
        if let Some((dr, dc)) = step {
            let mv = |o: usize, d: isize, page: usize, n: usize| (o as isize + d * page as isize).clamp(0, n.saturating_sub(1) as isize) as usize;
            self.table_off = (mv(self.table_off.0, dr, TABLE_ROWS, rows), mv(self.table_off.1, dc, TABLE_COLS, cols));
        }
        let mut pick = None;
        let mut edit = None; // double-clicked cell
        let mut commit = None; // (cell, text) to write
        let mut cancel = false;
        egui::ScrollArea::both().auto_shrink([false, false]).show(ui, |ui| {
            egui::Grid::new("table").min_col_width(72.0).spacing([4.0, 0.0]).show(ui, |ui| {
                ui.label("");
                for c in c0..c1 {
                    ui.label(RichText::new(c.to_string()).small().color(muted));
                }
                ui.end_row();
                for r in r0..r1 {
                    ui.label(RichText::new(r.to_string()).small().color(muted));
                    for c in c0..c1 {
                        if self.edit_cell == Some((r, c)) {
                            // the cell being edited: Enter writes the value, Escape cancels
                            let te = ui.add(egui::TextEdit::singleline(&mut self.edit_text).desired_width(68.0).font(egui::TextStyle::Monospace));
                            if self.edit_focus {
                                // focused, the value selected: typing replaces it
                                te.request_focus();
                                if let Some(mut st) = egui::TextEdit::load_state(ui.ctx(), te.id) {
                                    let n = self.edit_text.chars().count();
                                    st.cursor.set_char_range(Some(egui::text::CCursorRange::two(
                                        egui::text::CCursor::new(0),
                                        egui::text::CCursor::new(n),
                                    )));
                                    st.store(ui.ctx(), te.id);
                                }
                                self.edit_focus = false;
                            }
                            if ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                                cancel = true;
                            } else if te.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)) {
                                commit = Some(((r, c), self.edit_text.clone()));
                            } else if te.lost_focus() {
                                cancel = true;
                            }
                            continue;
                        }
                        let v = self.view[r * cols + c];
                        let cell = ui
                            .selectable_label(self.cursor == Some((r, c)), RichText::new(fmt_value(v)).small().monospace())
                            .on_hover_text("double-click: edit (with \"write\" ticked)");
                        if cell.double_clicked() {
                            edit = Some((r, c));
                        } else if cell.clicked() {
                            pick = Some((r, c));
                        }
                    }
                    ui.end_row();
                }
            });
        });
        if pick.is_some() {
            self.cursor = pick;
        }
        if cancel {
            self.edit_cell = None;
        }
        if let Some((r, c)) = edit {
            self.cursor = Some((r, c));
            if !self.write {
                self.say("read-only: tick \"write\" (toolbar) to edit a value");
            } else {
                // the value as in the SHM (not averaged, no reference subtracted)
                let raw = self.frame.as_ref().and_then(|f| f.data.get(r * f.cols + c).copied());
                self.edit_text = raw.map(|v| format!("{v}")).unwrap_or_default();
                self.edit_cell = Some((r, c));
                self.edit_focus = true;
            }
        }
        if let Some(((r, c), text)) = commit {
            self.edit_cell = None;
            self.cursor = Some((r, c));
            self.w_value = text;
            if let Err(e) = self.write_values("edit") {
                self.say(e);
            }
        }
    }

    // ------------------------------------------------------------- cuts
    fn disp_value(&self, y: usize, x: usize) -> f64 {
        let (r, c) = self.to_src(y, x);
        self.view.get(r * self.src_dims().1 + c).copied().unwrap_or(f64::NAN)
    }

    /// The values along the line cut, one per displayed pixel of its length.
    fn cut_profile(&self) -> Option<(Vec<f64>, f32)> {
        let [a, b] = self.cut?;
        let (h, w) = self.disp_dims();
        if h == 0 || self.view.is_empty() {
            return None;
        }
        let len = ((b.0 - a.0).powi(2) + (b.1 - a.1).powi(2)).sqrt();
        let n = (len.ceil() as usize + 1).min(8192);
        let vals = (0..n)
            .map(|i| {
                let t = if n > 1 { i as f32 / (n - 1) as f32 } else { 0.0 };
                let y = ((a.0 + (b.0 - a.0) * t) as usize).min(h - 1);
                let x = ((a.1 + (b.1 - a.1) * t) as usize).min(w - 1);
                self.disp_value(y, x)
            })
            .collect();
        Some((vals, len))
    }

    /// The line cut's profile, its ends in SHM coordinates and its statistics.
    fn cut_panel(&self, painter: &egui::Painter, r: Rect, vals: &[f64], len: f32, border: Color32, muted: Color32) {
        let Some([a, b]) = self.cut else { return };
        let st = stats(vals);
        let range = if st.n > 0 && st.max > st.min { (st.min, st.max) } else { (st.min - 0.5, st.max + 0.5) };
        let (ra, rb) = (self.to_src(a.0 as usize, a.1 as usize), self.to_src(b.0 as usize, b.1 as usize));
        let text = format!(
            "line cut [{}, {}] -> [{}, {}]: {:.1} px, {} values, min {} max {} mean {}",
            ra.0,
            ra.1,
            rb.0,
            rb.1,
            len,
            vals.len(),
            fmt_value(st.min),
            fmt_value(st.max),
            fmt_value(st.mean)
        );
        painter.text(r.left_top(), Align2::LEFT_TOP, text, FontId::proportional(11.0), muted);
        let pr = Rect::from_min_max(r.min + egui::vec2(0.0, 16.0), r.max);
        plot::frame(painter, pr, border);
        plot::line(&painter.with_clip_rect(pr), pr, vals, range, plot::AMBER);
    }

    /// The displayed (y, x) the x/y cuts go through: the pixel under the mouse, else the
    /// picked one, else the centre.
    fn cross(&self) -> (usize, usize) {
        let (h, w) = self.disp_dims();
        self.hover.or(self.cursor).map(|(r, c)| self.to_disp(r, c)).unwrap_or((h / 2, w / 2))
    }

    /// The image, with the row profile below and the column profile on the right when the
    /// x/y cuts are on (both aligned with the image, zoom and pan included).
    fn image_area(&mut self, ui: &mut Ui, body: Rect, border: Color32, muted: Color32, fg: Color32) {
        if !self.xy_cuts {
            return self.image_view(ui, body, fg);
        }
        let img = Rect::from_min_max(body.min, Pos2::new(body.right() - 114.0, body.bottom() - 104.0));
        let col_r = Rect::from_min_max(Pos2::new(img.right() + 4.0, img.top()), Pos2::new(body.right(), img.bottom()));
        let row_r = Rect::from_min_max(Pos2::new(img.left(), img.bottom() + 4.0), Pos2::new(img.right(), body.bottom()));
        self.image_view(ui, img, fg);
        let (h, w) = self.disp_dims();
        let (cy, cx) = self.cross();
        let (r, s) = self.image_rect(img);
        let (lo, hi) = self.last_range;
        let painter = ui.painter();
        plot::frame(painter, row_r, border);
        plot::frame(painter, col_r, border);
        let row: Vec<Pos2> = (0..w)
            .map(|x| Pos2::new(r.left() + (x as f32 + 0.5) * s, plot::y_of(self.disp_value(cy, x), (lo, hi), row_r)))
            .filter(|p| p.x >= row_r.left() && p.x <= row_r.right())
            .collect();
        plot::polyline(&painter.with_clip_rect(row_r), row, plot::GREEN);
        let col: Vec<Pos2> = (0..h)
            .map(|y| {
                let v = self.disp_value(y, cx);
                let t = if v.is_finite() { ((v - lo) / (hi - lo)).clamp(0.0, 1.0) } else { 0.0 };
                Pos2::new(col_r.left() + col_r.width() * t as f32, r.top() + (y as f32 + 0.5) * s)
            })
            .filter(|p| p.y >= col_r.top() && p.y <= col_r.bottom())
            .collect();
        plot::polyline(&painter.with_clip_rect(col_r), col, plot::RED);
        let (sr, sc) = self.to_src(cy, cx);
        let corner = Pos2::new(col_r.left(), row_r.top());
        painter.text(corner, Align2::LEFT_TOP, format!("row {sr}\ncolumn {sc}"), FontId::proportional(11.0), muted);
    }

    /// The image at the zoom and centre; wheel, drag (pan, or the line cut), click and
    /// hover on it.
    fn image_view(&mut self, ui: &mut Ui, area: Rect, fg: Color32) {
        let (h, w) = self.disp_dims();
        if h == 0 || w == 0 {
            return;
        }
        let resp = ui.interact(area, egui::Id::unique("shm-image"), Sense::click_and_drag()).on_hover_cursor(egui::CursorIcon::Crosshair);
        // the wheel (and a pinch) zooms around the mouse
        if let Some(pos) = resp.hover_pos() {
            let (dy, pinch) = ui.input(|i| (i.smooth_scroll_delta.y, i.zoom_delta()));
            if dy != 0.0 || pinch != 1.0 {
                self.zoom_at(area, pos, 1.0015f32.powf(dy) * pinch);
            }
        }
        if resp.double_clicked() {
            self.fit();
        } else if self.cut_tool {
            if let Some(pos) = resp.interact_pointer_pos() {
                let p = self.disp_at(area, pos);
                if resp.drag_started() || self.cut.is_none() {
                    self.cut = Some([p, p]);
                } else if resp.dragged() {
                    if let Some(c) = self.cut.as_mut() {
                        c[1] = p;
                    }
                }
            }
        } else {
            if resp.dragged() {
                let (_, s) = self.image_rect(area);
                let d = resp.drag_delta();
                let (c0, r0) = self.center.unwrap_or((w as f32 / 2.0, h as f32 / 2.0));
                self.center = Some((c0 - d.x / s, r0 - d.y / s));
            }
            if resp.clicked() || resp.drag_started() {
                if let Some(p) = resp.interact_pointer_pos().and_then(|pos| self.pixel_at(area, pos)) {
                    self.cursor = Some(p);
                }
            }
        }
        self.hover = resp.hover_pos().and_then(|pos| self.pixel_at(area, pos));

        let (r, s) = self.image_rect(area);
        let painter = ui.painter_at(area);
        if let Some(t) = &self.texture {
            painter.image(t.id(), r, Rect::from_min_max(Pos2::ZERO, Pos2::new(1.0, 1.0)), Color32::WHITE);
        }
        let at = |y: f32, x: f32| Pos2::new(r.left() + x * s, r.top() + y * s);
        if self.xy_cuts {
            // the x/y cuts' lines, through the middle of the pixel
            let (y, x) = self.cross();
            let (yc, xc) = (y as f32 + 0.5, x as f32 + 0.5);
            painter.line_segment([at(yc, 0.0), at(yc, w as f32)], Stroke::new(1.5, plot::GREEN.gamma_multiply(0.7)));
            painter.line_segment([at(0.0, xc), at(h as f32, xc)], Stroke::new(1.5, plot::RED.gamma_multiply(0.7)));
        }
        if let Some([a, b]) = self.cut {
            painter.line_segment([at(a.0, a.1), at(b.0, b.1)], Stroke::new(1.5, plot::AMBER));
            for p in [a, b] {
                painter.circle_filled(at(p.0, p.1), 3.0, plot::AMBER);
            }
        }
        if let Some((y, x)) = self.cursor.map(|(r, c)| self.to_disp(r, c)) {
            let cell = Rect::from_min_size(at(y as f32, x as f32), egui::vec2(s.max(3.0), s.max(3.0)));
            painter.rect_stroke(cell, 0.0, Stroke::new(1.0, fg), StrokeKind::Outside);
        }
    }
}

impl eframe::App for Viewer {
    fn ui(&mut self, ui: &mut Ui, _frame: &mut eframe::Frame) {
        self.tick();
        let tab_height = match self.tab {
            crate::tools_ui::Tab::Latency => 340.0,
            crate::tools_ui::Tab::System => 420.0,
            _ => 270.0,
        };
        egui::Panel::bottom("tabs").exact_size(tab_height).show(ui, |ui| self.tabs_panel(ui));
        egui::Panel::left("list").default_size(LIST_WIDTH).resizable(true).show(ui, |ui| self.file_list(ui));
        egui::CentralPanel::default().show(ui, |ui| self.display(ui));
        // Redraw when the next frame is due, not continuously: egui redraws the whole window
        // each time. Mouse and keyboard events redraw at once anyway.
        // tick() just looked at the SHM unless there is none to read (none selected, gone,
        // unreadable, paused): then only the slow work is left.
        let period = Duration::from_secs_f64(1.0 / self.fps);
        let since = self.last_read.elapsed();
        let next = if since >= period { IDLE } else { (period - since).clamp(TICK, IDLE) };
        ui.ctx().request_repaint_after(next);
    }
}

pub fn fmt_value(v: f64) -> String {
    if !v.is_finite() {
        format!("{v}")
    } else if v == v.trunc() && v.abs() < 1e15 {
        format!("{}", v as i64)
    } else if v.abs() >= 1e5 || v.abs() < 1e-3 {
        format!("{v:.4e}")
    } else {
        format!("{v:.5}")
    }
}

/// The SHM list's columns, right of the name (px): shape, type, rate, GPU
const LIST_SHAPE_W: f32 = 58.0;
const LIST_TYPE_W: f32 = 50.0;
const LIST_RATE_W: f32 = 50.0;
const LIST_GPU_W: f32 = 26.0;
