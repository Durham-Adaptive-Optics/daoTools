//! The viewer: the SHM list, the selected SHM (image, line, bars, table or value; ranges,
//! rotation, flips, averages, reference, trend / histogram strip; zoom, pan, cursor), the
//! toolbar and the refresh loop. The tabs are in tools_ui.rs. The same features as
//! daoShmTui (app.rs), with buttons for its keys.

use std::cell::Cell;
use std::collections::VecDeque;
use std::path::PathBuf;
use std::rc::Rc;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use gpui_kit::component::{
    button::{Button, ButtonVariants},
    checkbox::Checkbox,
    input::{Input, InputEvent as TextEvent, InputState},
    ActiveTheme, Sizable,
};
use gpui_kit::prelude::FluentBuilder;
use gpui_kit::*;

use crate::cmap::{Scale, CMAPS};
use crate::dao::Dao;
use crate::shm::{npy_bytes, Frame, Part, Registry};
use crate::tools::{DaqConfig, Recording, Session, SnapFile};
use crate::tools_ui::{Action, LatData, Tab};

const WRITE_HINT: &str = "allow changes (as --write): set, randomise, edit, load and create SHMs; latency \
measurements, snapshots, DAQ and tmux actions";
const TICK: Duration = Duration::from_millis(15); // the loop; frames at most `fps` a second
const SCAN: Duration = Duration::from_secs(1); // rescan of the directories
const MAX_TEXTURE: usize = 4096; // the scaled-up image, at most this many pixels a side
const HIST_LEN: usize = 600; // trend points
const FPS_STEPS: [f64; 6] = [2.0, 5.0, 10.0, 20.0, 30.0, 60.0];
const LIST_WIDTH: f32 = 360.0; // the name, then shape, type, rate and GPU columns
const TABLE_ROWS: usize = 32; // the table window
const TABLE_COLS: usize = 16;
const MAX_POINTS: usize = 1000; // line and bars: at most this many segments drawn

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
    pub filter: Entity<InputState>,
    sort: Sort,
    pub selected: Option<PathBuf>,
    pub frame: Option<Frame>,
    pub view: Vec<f64>, // the frame shown: averaged, minus the reference
    pub stats: Stats,
    notice: Option<String>,
    image: Option<Arc<RenderImage>>,
    image_k: usize,                      // the image's pixels per SHM pixel
    stale_images: Vec<Arc<RenderImage>>, // to drop from the GPU atlas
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
    // zoom (1: the whole image fits), the displayed pixel at the centre, the drag
    zoom: f32,
    center: Option<(f32, f32)>,
    table_off: (usize, usize), // first row, column of the table
    cut_tool: bool,                  // drag on the image draws the line cut
    cut: Option<[(f32, f32); 2]>,    // the line cut, displayed (y, x) of its ends
    cut_drag: bool,
    xy_cuts: bool, // the row and column profiles beside the image
    drag: Option<Point<Pixels>>,
    view_bounds: Rc<Cell<Option<Bounds<Pixels>>>>,
    hover: Option<(usize, usize)>, // source (row, col)
    pub cursor: Option<(usize, usize)>, // source (row, col), picked by a click
    edit_cell: Option<(usize, usize)>,  // the table cell being edited (double-click)
    edit_input: Entity<InputState>,     // its field: Enter writes the value, leaving it cancels
    _edit_sub: Subscription,
    last_scan: Instant,
    // tabs and tools (tools_ui.rs)
    pub tab: Tab,
    pub message: String,
    pub confirm: Option<(String, Action)>,
    pub dao: Option<Result<Dao, String>>,
    pub rec: Option<Arc<Mutex<Recording>>>,
    pub rec_n: Entity<InputState>,
    pub rec_file: Entity<InputState>,
    pub lat_a: Option<PathBuf>,
    pub lat_b: Option<PathBuf>,
    pub lat_n: Entity<InputState>,
    pub lat_sessions: Vec<String>,
    pub lat_sel: usize,
    pub lat_data: Option<LatData>,
    pub last_lat: Instant,
    pub snaps: Vec<SnapFile>,
    pub snap_sel: usize,
    pub snap_name: Entity<InputState>,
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
    pub daq_value: Entity<InputState>,
    pub daq_root: Entity<InputState>,
    pub daq_file: Entity<InputState>,
    pub daq_io: Entity<InputState>,
    pub daq_state: Arc<Mutex<(Option<String>, String)>>,
    pub daq_polling: bool,
    /// the System tab: libdaoSysInfo, loaded when the tab is first shown
    pub sys: crate::sysinfo::Monitor,
    pub w_value: Entity<InputState>,
    pub w_random: Entity<InputState>,
    pub w_npy: Entity<InputState>,
    pub w_create: Entity<InputState>,
    pub info: Vec<(String, String)>,
    pub sems: Option<Vec<(usize, Vec<(i32, String)>)>>,
    pub nsem: usize,
    pub last_info: Instant,
}

fn input(window: &mut Window, cx: &mut Context<Viewer>, placeholder: &str, value: &str) -> Entity<InputState> {
    let (placeholder, value) = (placeholder.to_string(), value.to_string());
    cx.new(|cx| {
        let mut s = InputState::new(window, cx).placeholder(placeholder);
        if !value.is_empty() {
            s.set_value(value, window, cx);
        }
        s
    })
}

pub fn base(p: &std::path::Path) -> String {
    p.file_name().map(|n| n.to_string_lossy().trim_end_matches(".im.shm").to_string()).unwrap_or_default()
}

impl Viewer {
    pub fn new(a: crate::Args, window: &mut Window, cx: &mut Context<Self>) -> Self {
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
        cx.spawn_in(window, async move |this, cx| loop {
            cx.background_executor().timer(TICK).await;
            if this.update_in(cx, |v, window, cx| v.tick(window, cx)).is_err() {
                break;
            }
        })
        .detach();
        let edit_input = input(window, cx, "value", "");
        let _edit_sub = cx.subscribe_in(&edit_input, window, |v: &mut Viewer, input, ev: &TextEvent, window, cx| match ev {
            TextEvent::PressEnter { .. } => {
                let text = input.read(cx).value().trim().to_string();
                v.commit_edit(text, window, cx);
            }
            TextEvent::Blur => {
                v.edit_cell = None;
                cx.notify();
            }
            _ => {}
        });
        Viewer {
            edit_cell: None,
            edit_input,
            _edit_sub,
            reg,
            write: a.write,
            snapdir: a.snapdir,
            filter: input(window, cx, "filter (words, all must match)", ""),
            sort: Sort::Name,
            selected,
            frame: None,
            view: Vec::new(),
            stats: Stats::default(),
            notice: None,
            image: None,
            image_k: 1,
            stale_images: Vec::new(),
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
            cut_drag: false,
            xy_cuts: false,
            drag: None,
            view_bounds: Rc::new(Cell::new(None)),
            hover: None,
            cursor: None,
            last_scan: Instant::now(),
            tab: Tab::Meta,
            message: String::new(),
            confirm: None,
            dao: None,
            rec: None,
            rec_n: input(window, cx, "frames", "100"),
            rec_file: input(window, cx, "file (.npy: frames; .npz: + cnt0, cnt2, timestamps)", ""),
            lat_a: None,
            lat_b: None,
            lat_n: input(window, cx, "window (-n)", "100"),
            lat_sessions: Vec::new(),
            lat_sel: 0,
            lat_data: None,
            last_lat: long_ago,
            snaps: Vec::new(),
            snap_sel: 0,
            snap_name: input(window, cx, "name (empty: a time stamp)", ""),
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
            daq_value: input(window, cx, "value (empty: unset)", ""),
            daq_root: input(window, cx, "root storage", &daq_root),
            daq_file: input(window, cx, "file source (absolute path)", ""),
            daq_io: input(window, cx, "configuration file (YAML)", &format!("{cwd}/daq.yaml")),
            daq_state: Arc::new(Mutex::new((None, String::new()))),
            daq_polling: false,
            sys: crate::sysinfo::Monitor::default(),
            w_value: input(window, cx, "value", "0"),
            w_random: input(window, cx, "min max", "0 1"),
            w_npy: input(window, cx, ".npy file", ""),
            w_create: input(window, cx, "name shape [type], e.g. myShm 128,128 float32", ""),
            info: Vec::new(),
            sems: None,
            nsem: 0,
            last_info: long_ago,
        }
    }

    /// Double-click on a table cell: its field, with the value as in the SHM (not averaged,
    /// no reference subtracted); only with "write" ticked.
    fn start_edit(&mut self, r: usize, c: usize, window: &mut Window, cx: &mut Context<Self>) {
        if !self.write {
            self.say("read-only: tick \"write\" (toolbar) to edit a value");
            return;
        }
        let raw = self.frame.as_ref().and_then(|f| f.data.get(r * f.cols + c).copied());
        let text = raw.map(|v| format!("{v}")).unwrap_or_default();
        self.edit_input.update(cx, |s, cx| {
            s.set_value(text, window, cx);
            s.focus(window, cx);
            s.select_all(window, cx); // typing replaces the value
        });
        self.edit_cell = Some((r, c));
    }

    /// Enter in the cell's field: the value written to the SHM (libdao), as "edit picked pixel".
    fn commit_edit(&mut self, text: String, window: &mut Window, cx: &mut Context<Self>) {
        let Some(cell) = self.edit_cell.take() else { return };
        self.cursor = Some(cell);
        self.w_value.update(cx, |s, cx| s.set_value(text, window, cx));
        if let Err(e) = self.write_values("edit", cx) {
            self.say(e);
        }
        cx.notify();
    }

    pub fn say(&mut self, m: impl Into<String>) {
        self.message = m.into();
    }

    /// The SHMs of the list: every word of the filter in the path, sorted.
    pub fn visible(&self, cx: &App) -> Vec<PathBuf> {
        let filter = self.filter.read(cx).value().to_lowercase();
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
    fn tick(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        for old in self.stale_images.drain(..) {
            let _ = window.drop_image(old);
        }
        if self.tools_tick(window, cx) {
            cx.notify();
        }
        if self.last_scan.elapsed() >= SCAN {
            self.reg.scan();
            self.last_scan = Instant::now();
            cx.notify();
        }
        let Some(path) = self.selected.clone() else {
            return;
        };
        let Some(f) = self.reg.get(&path) else {
            if self.notice.is_none() {
                self.notice = Some("the SHM is gone: waiting for it to come back".into());
                self.force = true;
                cx.notify();
            }
            return;
        };
        if (self.tab == Tab::Meta || self.tab == Tab::Sems) && self.last_info.elapsed() >= SCAN {
            self.info = f.meta();
            self.sems = f.sem_users();
            self.nsem = f.nsem;
            self.last_info = Instant::now();
            cx.notify();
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
            self.rebuild_image();
            cx.notify();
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
    /// SHM pixels -> screen pixels at this zoom: the image is scaled up (nearest
    /// neighbour) that much, the renderer filters linearly in between.
    fn wanted_k(&self, h: usize, w: usize) -> usize {
        let fit = match self.view_bounds.get() {
            Some(b) => (b.size.width.as_f32() / w as f32).min(b.size.height.as_f32() / h as f32),
            None => 512.0 / h.max(w) as f32,
        };
        ((fit * self.zoom).ceil().max(1.0) as usize).min((MAX_TEXTURE / h.max(w)).max(1))
    }

    fn rebuild_image(&mut self) {
        let img = if self.effective_mode() == Mode::Image && self.frame.is_some() { Some(self.render_image()) } else { None };
        if let Some(old) = std::mem::replace(&mut self.image, img) {
            self.stale_images.push(old);
        }
    }

    /// The view through the colour map, rotated and flipped, k x k pixels per SHM pixel.
    fn render_image(&mut self) -> Arc<RenderImage> {
        let (h, w) = self.disp_dims();
        let k = self.wanted_k(h, w);
        self.image_k = k;
        let table = CMAPS[self.cmap].table(self.reversed);
        let (lo, hi) = self.range();
        let span = hi - lo;
        let cols = self.src_dims().1;
        let (iw, ih) = (w * k, h * k);
        let mut buf = vec![0u8; iw * ih * 4];
        let mut line = vec![0u8; iw * 4];
        for y in 0..h {
            for x in 0..w {
                let (r, c) = self.to_src(y, x);
                let v = self.view[r * cols + c];
                let px = if v.is_finite() {
                    let t = ((v - lo) / span).clamp(0.0, 1.0);
                    let (cr, cg, cb) = table[(self.scale.apply(t) * 255.0).round() as usize];
                    [cb, cg, cr, 255] // BGRA
                } else {
                    [255, 0, 255, 255] // NaN / inf: magenta
                };
                for dx in 0..k {
                    line[(x * k + dx) * 4..(x * k + dx) * 4 + 4].copy_from_slice(&px);
                }
            }
            for dy in 0..k {
                let o = (y * k + dy) * iw * 4;
                buf[o..o + iw * 4].copy_from_slice(&line);
            }
        }
        let img = image::RgbaImage::from_raw(iw as u32, ih as u32, buf).expect("buffer size");
        Arc::new(RenderImage::new(vec![image::Frame::new(img)]))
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
        if let Some(old) = self.image.take() {
            self.stale_images.push(old);
        }
        self.force = true;
    }

    /// redraw with new settings (re-read the frame when `reread`)
    fn redraw(&mut self, reread: bool, cx: &mut Context<Self>) {
        if reread {
            self.avg_buf.clear();
            self.avg_sum.clear();
            self.force = true;
        } else {
            self.process();
            self.rebuild_image();
        }
        cx.notify();
    }

    // ------------------------------------------------------------- zoom, pan, cursor
    /// The screen rectangle of the whole (displayed) image, and screen pixels per pixel.
    fn image_rect(bounds: Bounds<Pixels>, h: usize, w: usize, zoom: f32, center: Option<(f32, f32)>) -> (Bounds<Pixels>, f32) {
        let s = (bounds.size.width.as_f32() / w as f32).min(bounds.size.height.as_f32() / h as f32) * zoom;
        let (cx0, cy0) = center.unwrap_or((w as f32 / 2.0, h as f32 / 2.0));
        let mid = bounds.center();
        let origin = point(mid.x - px(cx0 * s), mid.y - px(cy0 * s));
        (Bounds::new(origin, size(px(w as f32 * s), px(h as f32 * s))), s)
    }

    /// The source pixel under a window position, if on the image.
    fn pixel_at(&self, pos: Point<Pixels>) -> Option<(usize, usize)> {
        let (h, w) = self.disp_dims();
        if h == 0 || w == 0 {
            return None;
        }
        let (r, s) = Self::image_rect(self.view_bounds.get()?, h, w, self.zoom, self.center);
        let x = (pos.x - r.origin.x).as_f32() / s;
        let y = (pos.y - r.origin.y).as_f32() / s;
        (x >= 0.0 && y >= 0.0 && (x as usize) < w && (y as usize) < h).then(|| self.to_src(y as usize, x as usize))
    }

    fn on_wheel(&mut self, e: &ScrollEvent, cx: &mut Context<Self>) {
        let (h, w) = self.disp_dims();
        let Some(b) = self.view_bounds.get() else {
            return;
        };
        let dy = e.delta.pixel_delta(px(20.)).y.as_f32();
        if dy == 0.0 || h == 0 {
            return;
        }
        let (r, s) = Self::image_rect(b, h, w, self.zoom, self.center);
        // the point under the mouse stays under it
        let p = ((e.position.x - r.origin.x).as_f32() / s, (e.position.y - r.origin.y).as_f32() / s);
        let new_zoom = (self.zoom * 1.0015f32.powf(dy)).clamp(0.5, 256.0);
        let s2 = s / self.zoom * new_zoom;
        let mid = b.center();
        let ox = e.position.x.as_f32() - p.0 * s2;
        let oy = e.position.y.as_f32() - p.1 * s2;
        self.center = Some(((mid.x.as_f32() - ox) / s2, (mid.y.as_f32() - oy) / s2));
        self.zoom = new_zoom;
        if self.wanted_k(h, w) != self.image_k {
            self.rebuild_image(); // sharper (or lighter) for this zoom
        }
        cx.notify();
    }

    fn on_drag(&mut self, pos: Point<Pixels>, cx: &mut Context<Self>) {
        let (h, w) = self.disp_dims();
        let (Some(last), Some(b)) = (self.drag, self.view_bounds.get()) else {
            return;
        };
        let (_, s) = Self::image_rect(b, h, w, self.zoom, self.center);
        let (c0, r0) = self.center.unwrap_or((w as f32 / 2.0, h as f32 / 2.0));
        self.center = Some((c0 - (pos.x - last.x).as_f32() / s, r0 - (pos.y - last.y).as_f32() / s));
        self.drag = Some(pos);
        cx.notify();
    }

    fn fit(&mut self, cx: &mut Context<Self>) {
        self.zoom = 1.0;
        self.center = None;
        self.rebuild_image();
        cx.notify();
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
    fn file_list(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (active, muted, border) = (cx.theme().list_active, cx.theme().muted_foreground, cx.theme().border);
        let rows = self
            .visible(cx)
            .into_iter()
            .enumerate()
            .filter_map(|(i, p)| self.reg.get(&p).map(|f| (i, f)))
            .map(|(i, f)| {
                let path = f.path.clone();
                let shape = f.shape.iter().map(|s| s.to_string()).collect::<Vec<_>>().join("x");
                let is_sel = self.selected.as_ref() == Some(&f.path);
                let dtype = f.dtype.map(|d| d.name()).unwrap_or("?");
                let rate = format!("{:.0} Hz", f.rate);
                let gpu = if f.gpu { "GPU" } else { "" };
                div()
                    .id(("shm", i))
                    .flex()
                    .flex_row()
                    .justify_between()
                    .gap_1()
                    .px_2()
                    .text_xs()
                    .cursor_pointer()
                    .when(is_sel, |d| d.bg(active))
                    .on_click(cx.listener(move |v, _, _, cx| {
                        v.select(Some(path.clone()));
                        cx.notify();
                    }))
                    .child(div().flex_1().min_w_0().truncate().child(base(&f.path)))
                    // columns: shape, type, rate, GPU
                    .child(div().flex_none().w(px(58.)).text_right().text_color(muted).child(shape))
                    .child(div().flex_none().w(px(50.)).pl_1().text_color(muted).child(dtype))
                    .child(div().flex_none().w(px(46.)).text_right().text_color(muted).child(rate))
                    .child(div().flex_none().w(px(26.)).text_right().text_color(muted).child(gpu))
            })
            .collect::<Vec<_>>();
        let n = rows.len();
        div()
            .flex()
            .flex_col()
            .w(px(LIST_WIDTH))
            .flex_none()
            .h_full()
            .border_r_1()
            .border_color(border)
            .child(div().p_1().child(Input::new(&self.filter).small()))
            .child(
                div().flex().flex_row().gap_1().px_1().pb_1().items_center().text_xs().text_color(muted)
                    .child(format!("{n} SHMs, sort:"))
                    .child(Button::new("sort").xsmall().label(match self.sort {
                        Sort::Name => "name",
                        Sort::Rate => "rate",
                        Sort::Size => "size",
                    })
                    .on_click(cx.listener(|v, _, _, cx| {
                        v.sort = match v.sort {
                            Sort::Name => Sort::Rate,
                            Sort::Rate => Sort::Size,
                            Sort::Size => Sort::Name,
                        };
                        cx.notify();
                    }))),
            )
            .child(div().id("files").flex_1().overflow_y_scroll().children(rows))
    }

    /// The box that allows the writes while it runs, as --write (toolbar and Write tab).
    pub fn write_box(&self, id: &'static str, label: &'static str, cx: &mut Context<Self>) -> impl IntoElement {
        let this = cx.entity().downgrade();
        let warn = cx.theme().warning;
        Checkbox::new(id)
            .xsmall()
            .label(label)
            .checked(self.write)
            .when(self.write, |c| c.text_color(warn))
            .tooltip(WRITE_HINT)
            .on_click(move |on, window, cx| {
                let on = *on;
                let _ = this.update(cx, |v, cx| {
                    v.write = on;
                    v.say(if on { "writes allowed" } else { "read-only" });
                    window.set_window_title(crate::title(on));
                    cx.notify();
                });
            })
    }

    fn toolbar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let depth = self.frame.as_ref().map(|f| f.depth).unwrap_or(0);
        let complex = self.frame.as_ref().map(|f| f.dtype.is_complex()).unwrap_or(false);
        let image = self.effective_mode() == Mode::Image;
        let b = |id: &'static str, label: String| Button::new(id).xsmall().label(label);
        div()
            .flex()
            .flex_row()
            .flex_wrap()
            .gap_1()
            .p_1()
            .items_center()
            .child(self.write_box("write", "write", cx))
            .child(b("mode", format!("view: {}", self.mode.name())).on_click(cx.listener(|v, _, _, cx| {
                v.mode = v.mode.next();
                v.redraw(false, cx);
            })))
            .child(b("cmap", format!("{}", CMAPS[self.cmap].name())).on_click(cx.listener(|v, _, _, cx| {
                v.cmap = (v.cmap + 1) % CMAPS.len();
                v.redraw(false, cx);
            })))
            .child(b("rev", if self.reversed { "reversed".into() } else { "normal".into() }).on_click(cx.listener(
                |v, _, _, cx| {
                    v.reversed = !v.reversed;
                    v.redraw(false, cx);
                },
            )))
            .child(b("scale", format!("scale: {}", self.scale.name())).on_click(cx.listener(|v, _, _, cx| {
                v.scale = v.scale.next();
                v.redraw(false, cx);
            })))
            .child(b("range", format!("range: {}", self.range.name())).on_click(cx.listener(|v, _, _, cx| {
                v.range = v.range.next();
                v.redraw(false, cx);
            })))
            .child(
                b("lock", if self.range == RangeMode::Locked { "unlock".into() } else { "lock range".into() })
                    .when(self.range == RangeMode::Locked, |b| b.primary())
                    .on_click(cx.listener(|v, _, _, cx| {
                        if v.range == RangeMode::Locked {
                            v.range = RangeMode::MinMax;
                        } else {
                            v.locked = Some(v.last_range);
                            v.range = RangeMode::Locked;
                        }
                        v.redraw(false, cx);
                    })),
            )
            .when(image, |d| {
                d.child(b("rot", format!("rot {}°", self.rot as u32 * 90)).on_click(cx.listener(|v, _, _, cx| {
                    v.rot = (v.rot + 1) % 4;
                    v.cut = None;
                    v.center = None;
                    v.redraw(false, cx);
                })))
                .child(b("flipx", "flip x".into()).when(self.flipx, |b| b.primary()).on_click(cx.listener(
                    |v, _, _, cx| {
                        v.flipx = !v.flipx;
                        v.cut = None;
                        v.redraw(false, cx);
                    },
                )))
                .child(b("flipy", "flip y".into()).when(self.flipy, |b| b.primary()).on_click(cx.listener(
                    |v, _, _, cx| {
                        v.flipy = !v.flipy;
                        v.cut = None;
                        v.redraw(false, cx);
                    },
                )))
                .child(b("fit", format!("fit (×{:.1})", self.zoom)).on_click(cx.listener(|v, _, _, cx| v.fit(cx))))
                .child(b("cut", "line cut".into()).when(self.cut_tool, |b| b.primary()).on_click(cx.listener(
                    |v, _, _, cx| {
                        v.cut_tool = !v.cut_tool;
                        v.say(if v.cut_tool { "line cut: drag on the image from one end to the other" } else { "" });
                        cx.notify();
                    },
                )))
                .when(self.cut.is_some(), |d| {
                    d.child(b("cutclear", "clear cut".into()).on_click(cx.listener(|v, _, _, cx| {
                        v.cut = None;
                        cx.notify();
                    })))
                })
                .child(b("xy", "x/y cuts".into()).when(self.xy_cuts, |b| b.primary()).on_click(cx.listener(
                    |v, _, _, cx| {
                        v.xy_cuts = !v.xy_cuts;
                        cx.notify();
                    },
                )))
            })
            .child(b("avg", format!("avg {}", self.avg)).when(self.avg > 1, |b| b.primary()).on_click(cx.listener(
                |v, _, _, cx| {
                    v.avg = match v.avg {
                        1 => 4,
                        4 => 16,
                        16 => 64,
                        _ => 1,
                    };
                    v.avg_buf.clear();
                    v.avg_sum.clear();
                    v.say(format!("average of the last {} frames shown", v.avg));
                    cx.notify();
                },
            )))
            .child(
                b("ref", if self.reference.is_some() { "− reference".into() } else { "reference".into() })
                    .when(self.reference.is_some(), |b| b.primary())
                    .on_click(cx.listener(|v, _, _, cx| {
                        if v.reference.is_some() {
                            v.reference = None;
                            v.say("reference cleared");
                        } else if let Some(f) = &v.frame {
                            v.reference = Some(f.data.clone());
                            v.say("frame − reference shown (click again: clear)");
                        }
                        v.redraw(false, cx);
                    })),
            )
            .child(
                b(
                    "strip",
                    match self.strip {
                        Strip::Off => "strip: off".into(),
                        Strip::Trend => "strip: trend".into(),
                        Strip::Hist => "strip: histogram".into(),
                    },
                )
                .on_click(cx.listener(|v, _, _, cx| {
                    v.strip = match v.strip {
                        Strip::Off => Strip::Trend,
                        Strip::Trend => Strip::Hist,
                        Strip::Hist => Strip::Off,
                    };
                    cx.notify();
                })),
            )
            .when(self.strip == Strip::Trend, |d| {
                d.child(b("trend", self.trend.name().into()).on_click(cx.listener(|v, _, _, cx| {
                    v.trend = v.trend.next();
                    v.hist.clear();
                    cx.notify();
                })))
            })
            .when(depth > 0, |d| {
                d.child(b("prev", "◀".into()).on_click(cx.listener(|v, _, _, cx| {
                    if v.slice > 0 {
                        v.slice -= 1;
                        v.redraw(true, cx);
                    }
                })))
                .child(div().text_xs().child(format!("slice {}/{}", self.slice + 1, depth)))
                .child(b("next", "▶".into()).on_click(cx.listener(move |v, _, _, cx| {
                    if v.slice + 1 < depth {
                        v.slice += 1;
                        v.redraw(true, cx);
                    }
                })))
            })
            .when(complex, |d| {
                d.child(b("part", format!("part: {}", self.part.name())).on_click(cx.listener(|v, _, _, cx| {
                    v.part = v.part.next();
                    v.redraw(true, cx);
                })))
            })
            .child(b("pause", if self.paused { "paused".into() } else { "pause".into() }).when(self.paused, |b| b.primary()).on_click(
                cx.listener(|v, _, _, cx| {
                    v.paused = !v.paused;
                    v.force = !v.paused;
                    cx.notify();
                }),
            ))
            .child(b("fps", format!("≤{} fps", self.fps)).on_click(cx.listener(|v, _, _, cx| {
                let i = FPS_STEPS.iter().position(|f| *f >= v.fps).unwrap_or(0);
                v.fps = FPS_STEPS[(i + 1) % FPS_STEPS.len()];
                cx.notify();
            })))
            .child(b("save", "save .npy".into()).on_click(cx.listener(|v, _, _, cx| {
                v.save_npy();
                cx.notify();
            })))
    }

    fn display(&mut self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, border, fg) = (cx.theme().muted_foreground, cx.theme().border, cx.theme().foreground);
        let range = self.range();
        let mode = self.effective_mode();
        let body: AnyElement = if let Some(n) = &self.notice {
            div().text_color(muted).child(n.clone()).into_any_element()
        } else if self.frame.is_none() {
            div()
                .text_color(muted)
                .child(if self.selected.is_some() { "no data" } else { "select a shared memory" })
                .into_any_element()
        } else {
            match mode {
                Mode::Image => match &self.image {
                    Some(img) => self.image_area(img.clone(), cx),
                    None => div().into_any_element(),
                },
                Mode::Line => line_plot(&self.view, range, rgb(0x3b82f6).into(), border).into_any_element(),
                Mode::Bars => bar_plot(&self.view, range, rgb(0x3b82f6).into(), border).into_any_element(),
                Mode::Table => self.table(cx).into_any_element(),
                Mode::Value | Mode::Auto => {
                    let v = self.view.first().copied().unwrap_or(f64::NAN);
                    div()
                        .flex()
                        .flex_col()
                        .items_center()
                        .child(div().text_size(px(64.)).child(fmt_value(v)))
                        .child(div().text_color(muted).child(self.selected.as_ref().map(|p| base(p)).unwrap_or_default()))
                        .into_any_element()
                }
            }
        };
        let st = self.stats;
        let status = match &self.frame {
            Some(f) => {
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
            None => String::new(),
        };
        let strip: Option<AnyElement> = match self.strip {
            Strip::Off => None,
            Strip::Trend => Some(trend_plot(&self.hist, border, fg).into_any_element()),
            Strip::Hist => Some(histogram(&self.view, range, rgb(0x3b82f6).into(), border).into_any_element()),
        };
        div()
            .flex()
            .flex_col()
            .flex_1()
            .min_w_0()
            .h_full()
            .child(self.toolbar(cx))
            .child(
                // min size 0 and clipped: the image must not push the panels
                div().flex_1().min_h_0().min_w_0().overflow_hidden().flex().items_center().justify_center().p_2().child(body),
            )
            .when_some(self.cut_panel(mode, border, muted), |d, c| d.child(div().h(px(130.)).flex_none().px_2().child(c)))
            .when_some(strip, |d, s| d.child(div().h(px(110.)).flex_none().px_2().child(s)))
            .child(div().px_2().pb_1().text_xs().text_color(muted).child(status))
    }

    /// The values as a table: a window of TABLE_ROWS x TABLE_COLS cells, moved by the arrows.
    fn table(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (rows, cols) = self.src_dims();
        let (muted, active) = (cx.theme().muted_foreground, cx.theme().list_active);
        let (r0, c0) = (self.table_off.0.min(rows.saturating_sub(1)), self.table_off.1.min(cols.saturating_sub(1)));
        let (r1, c1) = ((r0 + TABLE_ROWS).min(rows), (c0 + TABLE_COLS).min(cols));
        let step = |id: &'static str, label: &'static str, dr: isize, dc: isize| {
            Button::new(id).xsmall().label(label).on_click(cx.listener(move |v, _, _, cx| {
                let (rows, cols) = v.src_dims();
                let mv = |o: usize, d: isize, page: usize, n: usize| {
                    (o as isize + d * page as isize).clamp(0, n.saturating_sub(1) as isize) as usize
                };
                v.table_off = (mv(v.table_off.0, dr, TABLE_ROWS, rows), mv(v.table_off.1, dc, TABLE_COLS, cols));
                cx.notify();
            }))
        };
        div()
            .size_full()
            .flex()
            .flex_col()
            .text_xs()
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_1()
                    .items_center()
                    .pb_1()
                    .child(step("tup", "▲", -1, 0))
                    .child(step("tdown", "▼", 1, 0))
                    .child(step("tleft", "◀", 0, -1))
                    .child(step("tright", "▶", 0, 1))
                    .child(div().text_color(muted).child(format!(
                        "rows {r0}-{} of {rows}, columns {c0}-{} of {cols}",
                        r1.saturating_sub(1),
                        c1.saturating_sub(1)
                    ))),
            )
            .child(
                div().flex().flex_row().child(div().w(px(48.)).flex_none()).children(
                    (c0..c1).map(|c| div().w(px(80.)).flex_none().text_color(muted).child(c.to_string())),
                ),
            )
            .children((r0..r1).map(|r| {
                div().flex().flex_row().child(div().w(px(48.)).flex_none().text_color(muted).child(r.to_string())).children(
                    (c0..c1).map(|c| {
                        let v = self.view[r * cols + c];
                        let sel = self.cursor == Some((r, c));
                        if self.edit_cell == Some((r, c)) {
                            // the cell being edited: Enter writes, Escape or a click elsewhere cancels
                            return div()
                                .id(("cell", r * cols + c))
                                .w(px(80.))
                                .flex_none()
                                .on_key_down(cx.listener(|v, ev: &KeyDownEvent, _, cx| {
                                    if ev.keystroke.key == "escape" {
                                        v.edit_cell = None;
                                        cx.notify();
                                    }
                                }))
                                .child(Input::new(&self.edit_input).xsmall());
                        }
                        div()
                            .id(("cell", r * cols + c))
                            .w(px(80.))
                            .flex_none()
                            .when(sel, |d| d.bg(active))
                            .on_click(cx.listener(move |v, ev: &ClickEvent, window, cx| {
                                v.cursor = Some((r, c));
                                if ev.click_count() >= 2 {
                                    v.start_edit(r, c, window, cx);
                                }
                                cx.notify();
                            }))
                            .child(fmt_value(v))
                    }),
                )
            }))
    }

    // ------------------------------------------------------------- cuts
    /// The displayed (y, x) under a window position, as floats, clamped to the image.
    fn disp_at(&self, pos: Point<Pixels>) -> Option<(f32, f32)> {
        let (h, w) = self.disp_dims();
        if h == 0 || w == 0 {
            return None;
        }
        let (r, s) = Self::image_rect(self.view_bounds.get()?, h, w, self.zoom, self.center);
        let x = ((pos.x - r.origin.x).as_f32() / s).clamp(0.0, w as f32 - 1e-3);
        let y = ((pos.y - r.origin.y).as_f32() / s).clamp(0.0, h as f32 - 1e-3);
        Some((y, x))
    }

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

    /// The panel of the line cut's profile, when there is one.
    fn cut_panel(&self, mode: Mode, border: Hsla, muted: Hsla) -> Option<AnyElement> {
        if mode != Mode::Image {
            return None;
        }
        let (vals, len) = self.cut_profile()?;
        let [a, b] = self.cut?;
        let st = stats(&vals);
        let range = if st.n > 0 && st.max > st.min { (st.min, st.max) } else { (st.min - 0.5, st.max + 0.5) };
        let (ra, rb) = (self.to_src(a.0 as usize, a.1 as usize), self.to_src(b.0 as usize, b.1 as usize));
        Some(
            div()
                .size_full()
                .flex()
                .flex_col()
                .child(div().text_xs().text_color(muted).child(format!(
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
                )))
                .child(div().flex_1().child(line_plot(&vals, range, rgb(0xf59e0b).into(), border)))
                .into_any_element(),
        )
    }

    /// The displayed (y, x) the x/y cuts go through: the pixel under the mouse, else the
    /// picked one, else the centre.
    fn cross(&self) -> (usize, usize) {
        let (h, w) = self.disp_dims();
        self.hover.or(self.cursor).map(|(r, c)| self.to_disp(r, c)).unwrap_or((h / 2, w / 2))
    }

    /// The image, with the row profile below and the column profile on the right when the
    /// x/y cuts are on (both aligned with the image, zoom and pan included).
    fn image_area(&self, image: Arc<RenderImage>, cx: &mut Context<Self>) -> AnyElement {
        let img = self.image_view(image, cx);
        if !self.xy_cuts {
            return img.into_any_element();
        }
        let (h, w) = self.disp_dims();
        let (cy, cxx) = self.cross();
        let row: Vec<f64> = (0..w).map(|x| self.disp_value(cy, x)).collect();
        let col: Vec<f64> = (0..h).map(|y| self.disp_value(y, cxx)).collect();
        let (range, zoom, center) = (self.last_range, self.zoom, self.center);
        let (border, muted) = (cx.theme().border, cx.theme().muted_foreground);
        let (vb1, vb2) = (self.view_bounds.clone(), self.view_bounds.clone());
        let row_plot = canvas(
            |b, _, _| b,
            move |_, b, window, _| {
                window.paint_quad(outline(b, border, BorderStyle::default()));
                let Some(vb) = vb1.get() else { return };
                let (r, s) = Viewer::image_rect(vb, h, w, zoom, center);
                let pts: Vec<Point<Pixels>> = (0..w)
                    .map(|x| point(r.origin.x + px((x as f32 + 0.5) * s), y_of(row[x], range, b)))
                    .filter(|p| p.x >= b.origin.x && p.x <= b.origin.x + b.size.width)
                    .collect();
                paint_points(window, &pts, rgb(0x22c55e).into());
            },
        )
        .size_full();
        let col_plot = canvas(
            |b, _, _| b,
            move |_, b, window, _| {
                window.paint_quad(outline(b, border, BorderStyle::default()));
                let Some(vb) = vb2.get() else { return };
                let (r, s) = Viewer::image_rect(vb, h, w, zoom, center);
                let (lo, hi) = range;
                let pts: Vec<Point<Pixels>> = (0..h)
                    .map(|y| {
                        let v = col[y];
                        let t = if v.is_finite() { ((v - lo) / (hi - lo)).clamp(0.0, 1.0) } else { 0.0 };
                        point(b.origin.x + b.size.width * t as f32, r.origin.y + px((y as f32 + 0.5) * s))
                    })
                    .filter(|p| p.y >= b.origin.y && p.y <= b.origin.y + b.size.height)
                    .collect();
                paint_points(window, &pts, rgb(0xef4444).into());
            },
        )
        .size_full();
        let (sr, sc) = self.to_src(cy, cxx);
        div()
            .size_full()
            .flex()
            .flex_col()
            .child(
                div()
                    .flex_1()
                    .min_h_0()
                    .flex()
                    .flex_row()
                    .child(div().flex_1().min_w_0().h_full().child(img))
                    .child(div().w(px(110.)).flex_none().h_full().pl_1().child(col_plot)),
            )
            .child(
                div()
                    .h(px(100.))
                    .flex_none()
                    .flex()
                    .flex_row()
                    .pt_1()
                    .child(div().flex_1().min_w_0().h_full().child(row_plot))
                    .child(
                        div()
                            .w(px(110.))
                            .flex_none()
                            .pl_1()
                            .text_xs()
                            .text_color(muted)
                            .child(format!("row {sr}"))
                            .child(format!("column {sc}")),
                    ),
            )
            .into_any_element()
    }

    /// The image at the zoom and centre; wheel, drag (pan, or the line cut), click and
    /// hover on it.
    fn image_view(&self, image: Arc<RenderImage>, cx: &mut Context<Self>) -> impl IntoElement {
        let vb = self.view_bounds.clone();
        let (h, w) = self.disp_dims();
        let (zoom, center) = (self.zoom, self.center);
        let cursor = self.cursor.map(|(r, c)| self.to_disp(r, c));
        let cut = self.cut;
        let cross = if self.xy_cuts { Some(self.cross()) } else { None };
        let mark = cx.theme().foreground;
        div()
            .id("image")
            .size_full()
            .overflow_hidden()
            .cursor_crosshair()
            .on_scroll(cx.listener(|v, e: &ScrollEvent, _, cx| v.on_wheel(e, cx)))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|v, e: &MouseDownEvent, _, cx| {
                    if v.cut_tool {
                        if let Some(p) = v.disp_at(e.position) {
                            v.cut = Some([p, p]);
                            v.cut_drag = true;
                        }
                    } else if e.click_count >= 2 {
                        v.fit(cx);
                    } else {
                        v.drag = Some(e.position);
                        if let Some(p) = v.pixel_at(e.position) {
                            v.cursor = Some(p);
                        }
                    }
                    cx.notify();
                }),
            )
            .on_mouse_up(
                MouseButton::Left,
                cx.listener(|v, _: &MouseUpEvent, _, _| {
                    v.drag = None;
                    v.cut_drag = false;
                }),
            )
            .on_mouse_move(cx.listener(|v, e: &MouseMoveEvent, _, cx| {
                let pressed = e.pressed_button == Some(MouseButton::Left);
                if pressed && v.cut_drag {
                    if let (Some(p), Some(c)) = (v.disp_at(e.position), v.cut.as_mut()) {
                        c[1] = p;
                        cx.notify();
                    }
                } else if pressed && v.drag.is_some() {
                    v.on_drag(e.position, cx);
                } else {
                    v.drag = None;
                    v.cut_drag = false;
                }
                let h = v.pixel_at(e.position);
                if h != v.hover {
                    v.hover = h;
                    cx.notify();
                }
            }))
            .child(
                canvas(
                    move |bounds, _, _| {
                        vb.set(Some(bounds));
                        bounds
                    },
                    move |_, bounds, window, _| {
                        let (r, s) = Viewer::image_rect(bounds, h, w, zoom, center);
                        let _ = window.paint_image(bounds, r, Corners::default(), image.clone(), 0, false);
                        let at = |y: f32, x: f32| point(r.origin.x + px(x * s), r.origin.y + px(y * s));
                        if let Some((y, x)) = cross {
                            // the x/y cuts' lines, through the middle of the pixel
                            let (yc, xc) = (y as f32 + 0.5, x as f32 + 0.5);
                            let horiz = [at(yc, 0.0), at(yc, w as f32)];
                            let vert = [at(0.0, xc), at(h as f32, xc)];
                            paint_points(window, &horiz, rgba(0x22c55eaa).into());
                            paint_points(window, &vert, rgba(0xef4444aa).into());
                        }
                        if let Some([a, b]) = cut {
                            paint_points(window, &[at(a.0, a.1), at(b.0, b.1)], rgb(0xf59e0b).into());
                            for p in [a, b] {
                                let c = at(p.0, p.1);
                                let dot = Bounds::new(point(c.x - px(3.), c.y - px(3.)), size(px(6.), px(6.)));
                                window.paint_quad(fill(dot, rgb(0xf59e0b)));
                            }
                        }
                        if let Some((y, x)) = cursor {
                            let o = at(y as f32, x as f32);
                            let cell = Bounds::new(o, size(px(s.max(3.0)), px(s.max(3.0))));
                            if bounds.intersects(&cell) {
                                window.paint_quad(outline(cell, mark, BorderStyle::default()));
                            }
                        }
                    },
                )
                .size_full(),
            )
    }
}

/// A polyline through screen points.
fn paint_points(window: &mut Window, pts: &[Point<Pixels>], color: Hsla) {
    if pts.len() < 2 {
        return;
    }
    let mut path = PathBuilder::stroke(px(1.5));
    path.move_to(pts[0]);
    for p in &pts[1..] {
        path.line_to(*p);
    }
    if let Ok(p) = path.build() {
        window.paint_path(p, color);
    }
}

impl Render for Viewer {
    fn render(&mut self, _: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        div()
            .flex()
            .flex_col()
            .size_full()
            .bg(cx.theme().background)
            .text_color(cx.theme().foreground)
            .child(div().flex().flex_row().flex_1().min_h_0().child(self.file_list(cx)).child(self.display(cx)))
            .child(self.tabs_panel(cx))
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

fn y_of(v: f64, range: (f64, f64), b: Bounds<Pixels>) -> Pixels {
    let (lo, hi) = range;
    let t = if v.is_finite() { ((v - lo) / (hi - lo)).clamp(0.0, 1.0) } else { 0.0 };
    b.origin.y + b.size.height * (1.0 - t as f32)
}

/// A vector as a line, scaled to the range.
pub fn line_plot(data: &[f64], range: (f64, f64), line: Hsla, frame: Hsla) -> impl IntoElement {
    let data = data.to_vec();
    canvas(
        |bounds, _, _| bounds,
        move |_, bounds, window, _| {
            window.paint_quad(outline(bounds, frame, BorderStyle::default()));
            paint_line(window, bounds, &data, range, line);
        },
    )
    .size_full()
}

/// The min and max of each of at most MAX_POINTS segments of data: (x in 0..1, min, max).
/// Every peak stays visible however long the vector, and drawing stays cheap.
fn segments(data: &[f64]) -> Vec<(f32, f64, f64)> {
    let n = data.len();
    let m = n.min(MAX_POINTS).max(1);
    (0..m)
        .map(|i| {
            let (a, b) = (i * n / m, ((i + 1) * n / m).max(i * n / m + 1).min(n));
            let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
            for &v in data[a..b].iter().filter(|v| v.is_finite()) {
                lo = lo.min(v);
                hi = hi.max(v);
            }
            if lo > hi {
                (lo, hi) = (f64::NAN, f64::NAN);
            }
            let x = if n > 1 { (a as f32 + (b - a - 1) as f32 / 2.0) / (n - 1) as f32 } else { 0.5 };
            (x, lo, hi)
        })
        .collect()
}

pub fn paint_line(window: &mut Window, bounds: Bounds<Pixels>, data: &[f64], range: (f64, f64), line: Hsla) {
    if data.len() < 2 {
        return;
    }
    let x = |t: f32| bounds.origin.x + bounds.size.width * t;
    let mut path = PathBuilder::stroke(px(1.5));
    let mut started = false;
    for (t, lo, hi) in segments(data) {
        if !lo.is_finite() {
            continue;
        }
        // the segment's min and max, so that its peaks show
        for v in if lo == hi { vec![lo] } else { vec![lo, hi] } {
            let p = point(x(t), y_of(v, range, bounds));
            if started {
                path.line_to(p);
            } else {
                path.move_to(p);
                started = true;
            }
        }
    }
    if let Ok(p) = path.build() {
        window.paint_path(p, line);
    }
}

/// A vector as bars from 0 (or the range's edge when it does not contain 0); long vectors
/// as at most MAX_POINTS bars, each spanning its segment's values and 0.
fn bar_plot(data: &[f64], range: (f64, f64), color: Hsla, frame: Hsla) -> impl IntoElement {
    let segs = segments(data);
    canvas(
        |bounds, _, _| bounds,
        move |_, b, window, _| {
            window.paint_quad(outline(b, frame, BorderStyle::default()));
            let n = segs.len().max(1);
            let base = 0.0f64.clamp(range.0, range.1);
            let w = b.size.width / n as f32;
            for (i, (_, lo, hi)) in segs.iter().enumerate() {
                if !lo.is_finite() {
                    continue;
                }
                let top = y_of(hi.max(base), range, b);
                let bottom = y_of(lo.min(base), range, b);
                let x = b.origin.x + w * i as f32;
                let r = Bounds::new(point(x, top), size((w * 0.85).max(px(1.)), (bottom - top).max(px(1.))));
                window.paint_quad(fill(r, color));
            }
        },
    )
    .size_full()
}

/// The histogram of the values in the range (64 bins).
fn histogram(data: &[f64], range: (f64, f64), color: Hsla, frame: Hsla) -> impl IntoElement {
    const BINS: usize = 64;
    let mut counts = vec![0usize; BINS];
    let (lo, hi) = range;
    for &v in data.iter().filter(|v| v.is_finite()) {
        let t = ((v - lo) / (hi - lo)).clamp(0.0, 0.999_999);
        counts[(t * BINS as f64) as usize] += 1;
    }
    let max = *counts.iter().max().unwrap_or(&1).max(&1) as f32;
    canvas(
        |bounds, _, _| bounds,
        move |_, b, window, _| {
            window.paint_quad(outline(b, frame, BorderStyle::default()));
            let w = b.size.width / BINS as f32;
            for (i, c) in counts.iter().enumerate() {
                let h = b.size.height * (*c as f32 / max);
                let r = Bounds::new(point(b.origin.x + w * i as f32, b.origin.y + b.size.height - h), size(w * 0.9, h));
                window.paint_quad(fill(r, color));
            }
        },
    )
    .size_full()
}

/// The trend: a (and b, c for min / mean / max) over the last points.
fn trend_plot(hist: &VecDeque<HistPoint>, frame: Hsla, fg: Hsla) -> impl IntoElement {
    let a: Vec<f64> = hist.iter().map(|p| p.a).collect();
    let b: Vec<f64> = hist.iter().map(|p| p.b).collect();
    let c: Vec<f64> = hist.iter().map(|p| p.c).collect();
    let all: Vec<f64> = a.iter().chain(&b).chain(&c).copied().filter(|v| v.is_finite()).collect();
    let st = stats(&all);
    let range = if st.n == 0 || st.max <= st.min { (st.min - 0.5, st.max + 0.5) } else { (st.min, st.max) };
    let label = if st.n > 0 { format!("{} .. {}", fmt_value(range.0), fmt_value(range.1)) } else { String::new() };
    div()
        .size_full()
        .relative()
        .child(
            canvas(
                |bounds, _, _| bounds,
                move |_, bounds, window, _| {
                    window.paint_quad(outline(bounds, frame, BorderStyle::default()));
                    paint_line(window, bounds, &a, range, rgb(0x3b82f6).into());
                    if b.iter().any(|v| v.is_finite()) {
                        paint_line(window, bounds, &b, range, rgb(0x22c55e).into());
                        paint_line(window, bounds, &c, range, rgb(0xef4444).into());
                    }
                },
            )
            .size_full(),
        )
        .child(div().absolute().top_1().left_2().text_xs().text_color(fg).child(label))
}
