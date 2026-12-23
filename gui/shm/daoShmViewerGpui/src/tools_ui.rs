//! The tabs below the view: metadata, semaphores, quick record, SHM-to-SHM latency,
//! snapshots, tmux sessions, DAQ, writes (--write) and help. The shared tools
//! (daoShmCore: tools.rs, dao.rs) do the work, as in daoShmTui's tabs.rs; confirmations in a
//! bar (yes / cancel).

use std::path::PathBuf;
use std::time::{Duration, Instant};

use gpui_kit::component::{
    button::{Button, ButtonVariants},
    checkbox::Checkbox,
    input::{Input, InputState},
    tab::{Tab as TabItem, TabBar},
    ActiveTheme, Disableable, Sizable,
};
use gpui_kit::prelude::FluentBuilder;
use gpui_kit::*;

use crate::dao::Dao;
use crate::shm::{now_epoch, DType, Part};
use crate::sysinfo::{self, Level};
use crate::tools::{self, DaqConfig, DaqSource, RecState};
use crate::view::{base, fmt_value, stats, Viewer};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Tab {
    Meta,
    Sems,
    Record,
    Latency,
    Snaps,
    Tmux,
    Daq,
    System,
    Write,
    Help,
}

const TABS: [(Tab, &str); 10] = [
    (Tab::Meta, "Metadata"),
    (Tab::Sems, "Semaphores"),
    (Tab::Record, "Record"),
    (Tab::Latency, "Latency"),
    (Tab::Snaps, "Snapshots"),
    (Tab::Tmux, "tmux"),
    (Tab::Daq, "DAQ"),
    (Tab::System, "System"),
    (Tab::Write, "Write"),
    (Tab::Help, "Help"),
];

pub enum Action {
    Write { path: PathBuf, raw: Vec<u8>, n: usize, what: String },
    SnapLoad(String),
    LatencyStop(String),
    DaqStart,
    DaqFinish,
    DaqRecover,
}

pub struct LatData {
    pub avg: f64,
    pub rms: f64,
    pub values: Vec<f64>,
    pub pop: usize,
    pub array: PathBuf,
}

const HELP: &str = "\
List: click an SHM to show it; the filter keeps the paths holding every word; sort by name, rate or size.
Image: wheel to zoom (around the mouse), drag to pan, double-click to fit, click to pick a pixel
  (its value in the status line, the trend's 'cursor pixel', the Write tab's 'edit').
Toolbar: view (auto: an image, a line for a vector, a value for a scalar; or image, line, bars,
  table, value), colour map and its direction, scale (linear, sqrt, log, asinh), range (min-max,
  percentiles, ±max) and lock it, rotation and flips, average of the last N frames, a reference
  frame subtracted, a trend (mean, std, min / mean / max, cursor pixel, frames per update) or
  histogram strip, cube slices, complex parts, pause, frames per second at most, save the frame
  as .npy in the current directory.
Tabs: the metadata; the semaphores and who waits on them; quick record of N frames (.npy, or .npz
  with cnt0, cnt2, timestamps); SHM-to-SHM latency (daoTimeDiff in tmux, start A and end B from
  the list); snapshots (daoSnapshot.py); tmux sessions and their output; DAQ sessions
  (daoDAQCli.py); the system: cores, real-time and pinned threads (red: preempted, amber:
  sharing their core), GPUs (libdaoSysInfo); the writes.
write (the \"write\" box, or --write): set, random, edit a value, load a .npy, create an SHM
  (through libdao), start and stop latency measurements, create and load snapshots, run DAQ
  sessions. Without it: read-only, nothing is written, no semaphore is taken.";

fn stamp() -> String {
    let t = now_epoch() as libc::time_t;
    // SAFETY: localtime_r with valid pointers
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&t, &mut tm) };
    format!("{:04}{:02}{:02}_{:02}{:02}{:02}", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec)
}

fn dtype_from(name: &str) -> Option<(DType, u8)> {
    Some(match name {
        "uint8" | "u8" => (DType::U8, 1),
        "int8" | "i8" => (DType::I8, 2),
        "uint16" | "u16" => (DType::U16, 3),
        "int16" | "i16" => (DType::I16, 4),
        "uint32" | "u32" => (DType::U32, 5),
        "int32" | "i32" => (DType::I32, 6),
        "uint64" | "u64" => (DType::U64, 7),
        "int64" | "i64" => (DType::I64, 8),
        "float32" | "f32" | "float" => (DType::F32, 9),
        "float64" | "f64" | "double" => (DType::F64, 10),
        "complex64" | "c64" => (DType::C64, 11),
        "complex128" | "c128" => (DType::C128, 12),
        _ => return None,
    })
}

fn expand(s: &str) -> String {
    match s.strip_prefix("~/") {
        Some(rest) => format!("{}/{}", std::env::var("HOME").unwrap_or_default(), rest),
        None => s.to_string(),
    }
}

/// The two SHMs of a running latency measurement, from its tmux pane's command
/// (daoTimeDiff -S 'start' 'end' 'measurement' -n N -L).
fn latency_shms(session: &str) -> Option<(PathBuf, PathBuf)> {
    let (_, out, _) =
        tools::run("tmux", &["list-panes", "-t", &format!("={session}"), "-F", "#{pane_start_command}"]).ok()?;
    let words: Vec<String> =
        out.split_whitespace().map(|w| w.trim_matches(|c| c == '\'' || c == '"').to_string()).collect();
    let i = words.iter().position(|w| w == "-S")?;
    Some((PathBuf::from(words.get(i + 1)?), PathBuf::from(words.get(i + 2)?)))
}

/// The program of a command line: the script of "python script.py", else the executable.
fn short_command(cmd: &str) -> String {
    let parts: Vec<&str> = cmd.split_whitespace().collect();
    let Some(first) = parts.first() else {
        return "?".into();
    };
    let exe = std::path::Path::new(first).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
    if exe.starts_with("python") && parts.len() > 1 {
        if parts[1] == "-c" {
            return format!("{exe} -c");
        }
        if parts[1] == "-m" && parts.len() > 2 {
            return parts[2].to_string();
        }
        if let Some(script) = parts[1..].iter().find(|a| !a.starts_with('-')) {
            return std::path::Path::new(script).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
        }
    }
    exe
}

fn fmt_time(t: f64) -> String {
    let tt = t as libc::time_t;
    // SAFETY: localtime_r with valid pointers
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&tt, &mut tm) };
    format!("{:04}-{:02}-{:02} {:02}:{:02}", tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min)
}

impl Viewer {
    fn text(&self, e: &Entity<InputState>, cx: &App) -> String {
        e.read(cx).value().trim().to_string()
    }

    fn need_write(&mut self) -> bool {
        if !self.write {
            self.say("read-only: tick \"write\" (toolbar, Write tab) or start with --write for this");
        }
        self.write
    }

    fn dao(&mut self) -> Result<&Dao, String> {
        if !self.write {
            return Err("read-only: tick \"write\" (toolbar, Write tab) or start with --write".into());
        }
        if self.dao.is_none() {
            self.dao = Some(Dao::load());
        }
        match self.dao.as_ref().unwrap() {
            Ok(d) => Ok(d),
            Err(e) => Err(e.clone()),
        }
    }

    fn ask(&mut self, msg: String, a: Action) {
        self.confirm = Some((msg, a));
    }

    // ------------------------------------------------------------------ periodic
    /// What the open tab needs refreshed; true when something changed.
    pub fn tools_tick(&mut self, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let mut changed = false;
        let done = self.snap_result.lock().unwrap().take();
        if let Some(m) = done {
            self.snap_busy = None;
            self.say(m);
            self.last_snaps = Instant::now() - Duration::from_secs(10);
            self.reg.scan();
            changed = true;
        }
        if let Some(r) = &self.rec {
            let g = r.lock().unwrap();
            let state_done = g.state == RecState::Done;
            let default = format!(
                "{}/{}_{}_{}frames.npy",
                std::env::var("DAODATA").unwrap_or_else(|_| ".".into()),
                base(&g.path),
                stamp(),
                g.cnt0.len()
            );
            drop(g);
            if self.tab == Tab::Record {
                changed = true; // progress
            }
            if state_done && self.rec_file.read(cx).value().is_empty() {
                self.rec_file.update(cx, |s, cx| s.set_value(default, window, cx));
            }
        }
        match self.tab {
            Tab::Latency if self.last_lat.elapsed() >= Duration::from_millis(500) => {
                self.last_lat = Instant::now();
                self.lat_sessions =
                    tools::tmux_sessions().into_iter().map(|s| s.name).filter(|n| n.starts_with(tools::LAT_PREFIX)).collect();
                self.lat_sel = self.lat_sel.min(self.lat_sessions.len().saturating_sub(1));
                self.lat_data = self.lat_sessions.get(self.lat_sel).cloned().and_then(|n| self.lat_values(&n));
                if self.lat_a.is_none() && self.lat_b.is_none() {
                    // a measurement started elsewhere: its two SHMs from its command
                    if let Some((a, b)) = self.lat_sessions.get(self.lat_sel).and_then(|n| latency_shms(n)) {
                        self.lat_a = Some(a);
                        self.lat_b = Some(b);
                    }
                }
                changed = true;
            }
            Tab::Snaps if self.last_snaps.elapsed() >= Duration::from_secs(2) => {
                self.last_snaps = Instant::now();
                self.snaps = tools::snapshots(&self.snapdir);
                self.snap_sel = self.snap_sel.min(self.snaps.len().saturating_sub(1));
                changed = true;
            }
            Tab::Tmux if self.last_tmux.elapsed() >= Duration::from_secs(1) => {
                self.last_tmux = Instant::now();
                self.sessions = tools::tmux_sessions();
                self.tmux_sel = self.tmux_sel.min(self.sessions.len().saturating_sub(1));
                self.tmux_text = match self.sessions.get(self.tmux_sel) {
                    Some(s) => tools::tmux_capture(&s.name, 500),
                    None => String::new(),
                };
                changed = true;
            }
            Tab::Daq if !self.daq_polling => {
                // the state, every 2 s, without blocking (daoDAQCli.py is slow to start)
                self.daq_polling = true;
                let st = self.daq_state.clone();
                std::thread::spawn(move || loop {
                    let r = tools::daq_cli(&["state"]);
                    *st.lock().unwrap() = match r {
                        Ok(out) => (out.rsplit(':').next().map(|s| s.trim().to_string()), String::new()),
                        Err(e) => (None, e),
                    };
                    std::thread::sleep(Duration::from_secs(2));
                });
            }
            Tab::Daq => changed = true,
            Tab::System => {
                if self.sys.tick() {
                    changed = true;
                }
            }
            _ => {}
        }
        changed
    }

    fn lat_values(&self, name: &str) -> Option<LatData> {
        let meas = tools::latency_meas(&self.reg.dirs, name);
        let (fa, fr, fx) = (
            self.reg.get(&tools::with_suffix(&meas, "Avg"))?,
            self.reg.get(&tools::with_suffix(&meas, "Rms"))?,
            self.reg.get(&tools::with_suffix(&meas, "Array"))?,
        );
        let avg = fa.read_frame(0, Part::Abs)?.data.first().copied()?;
        let rms = fr.read_frame(0, Part::Abs)?.data.first().copied()?;
        let arr = fx.read_frame(0, Part::Abs)?;
        let n = (fx.cnt0() as usize).min(arr.data.len());
        Some(LatData { avg, rms, values: arr.data[..n].to_vec(), pop: arr.data.len(), array: fx.path.clone() })
    }

    // ------------------------------------------------------------------ actions
    fn run_action(&mut self, a: Action) {
        let r: Result<String, String> = match a {
            Action::Write { path, raw, n, what } => {
                self.dao().and_then(|d| d.write(&path, &raw, n)).map(|_| format!("{}: {}", base(&path), what))
            }
            Action::SnapLoad(name) => {
                self.snap_busy = Some(format!("daoSnapshot.py load {name}…"));
                tools::snapshot_run("load", self.snapdir.clone(), name, self.snap_result.clone());
                Ok("loading the snapshot…".into())
            }
            Action::LatencyStop(name) => tools::latency_stop(&name).map(|_| format!("stopped {name}")),
            Action::DaqStart => tools::daq_start(&self.daq),
            Action::DaqFinish => tools::daq_cli(&["finish"]).map(|_| "DAQ session finished".into()),
            Action::DaqRecover => tools::daq_cli(&["recover"]).map(|_| "DAQ recovered".into()),
        };
        match r {
            Ok(m) | Err(m) => self.say(m),
        }
        self.last_lat = Instant::now() - Duration::from_secs(10);
    }

    pub(crate) fn write_values(&mut self, what: &str, cx: &App) -> Result<(), String> {
        let num = |s: &str| s.parse::<f64>().map_err(|_| format!("not a number: {s}"));
        let path = self.selected.clone().ok_or("no SHM selected")?;
        let fr = self.frame.as_ref().ok_or("no frame")?;
        let (d, es) = (fr.dtype, fr.dtype.size());
        let n = fr.raw.len() / es;
        match what {
            "edit" => {
                let x = num(&self.text(&self.w_value, cx))?;
                let (r, c) = self.cursor.ok_or("pick a pixel first: click it in the image or the table")?;
                let idx = fr.slice * fr.rows * fr.cols + r * fr.cols + c;
                let mut raw = fr.raw.clone();
                let mut b = Vec::new();
                tools::encode(d, x, &mut b);
                raw[idx * es..idx * es + es].copy_from_slice(&b);
                self.dao()?.write(&path, &raw, n)?;
                self.say(format!("{}[{r}, {c}] = {x}", base(&path)));
            }
            "set" => {
                let x = num(&self.text(&self.w_value, cx))?;
                let mut raw = Vec::with_capacity(fr.raw.len());
                for _ in 0..n {
                    tools::encode(d, x, &mut raw);
                }
                self.ask(format!("set every element of {} to {x}?", base(&path)), Action::Write { path, raw, n, what: format!("set to {x}") });
            }
            "random" => {
                let t = self.text(&self.w_random, cx);
                let parts: Vec<&str> = t.split_whitespace().collect();
                if parts.len() != 2 {
                    return Err("two numbers: min max".into());
                }
                let (lo, hi) = (num(parts[0])?, num(parts[1])?);
                let mut rng = tools::Rng::new();
                let mut raw = Vec::with_capacity(fr.raw.len());
                for _ in 0..n {
                    let u = rng.uniform();
                    tools::encode(d, if d.is_int() { (lo + u * (hi - lo + 1.0)).floor().min(hi) } else { lo + u * (hi - lo) }, &mut raw);
                }
                self.ask(
                    format!("fill {} with random values in [{lo}, {hi}]?", base(&path)),
                    Action::Write { path, raw, n, what: format!("random in [{lo}, {hi}]") },
                );
            }
            "npy" => {
                let file = PathBuf::from(expand(&self.text(&self.w_npy, cx)));
                let (descr, shape, data) = tools::read_npy(&file)?;
                let count: usize = shape.iter().product();
                if count != n {
                    return Err(format!("{} has {count} values {shape:?}, the SHM {n} {:?}", file.display(), fr.shape));
                }
                let raw = if descr == d.descr() {
                    data[..fr.raw.len()].to_vec()
                } else {
                    let vals = tools::npy_values(&descr, &data)?;
                    let mut raw = Vec::with_capacity(fr.raw.len());
                    for x in vals.iter().take(n) {
                        tools::encode(d, *x, &mut raw);
                    }
                    raw
                };
                let conv = if descr == d.descr() { String::new() } else { format!(" (converted {descr} -> {})", d.name()) };
                self.ask(
                    format!("write {} into {}{conv}?", file.display(), base(&path)),
                    Action::Write { path, raw, n, what: format!("loaded {}", file.display()) },
                );
            }
            _ => {}
        }
        Ok(())
    }

    fn create_shm(&mut self, cx: &App) -> Result<(), String> {
        let v = self.text(&self.w_create, cx);
        let parts: Vec<&str> = v.split_whitespace().collect();
        if parts.len() < 2 || !tools::valid_name(parts[0]) {
            return Err("name shape [type]: e.g. myShm 128,128 float32".into());
        }
        let mut size: Vec<u32> = parts[1].split(',').map(|s| s.trim().parse().unwrap_or(0)).collect();
        if size.is_empty() || size.len() > 3 || size.contains(&0) {
            return Err("shape: 1 to 3 sizes > 0, e.g. 128,128".into());
        }
        if size.len() == 1 {
            size.push(1);
        }
        let (_, atype) = dtype_from(parts.get(2).copied().unwrap_or("float32")).ok_or("type: float32, int16, uint16, ...")?;
        let path = self.reg.dirs[0].join(format!("{}.im.shm", parts[0]));
        if path.exists() {
            return Err(format!("{} exists", path.display()));
        }
        self.dao()?.create(&path, &size, atype)?;
        self.reg.scan();
        self.say(format!("created {}", path.display()));
        Ok(())
    }

    // ------------------------------------------------------------------ the panel
    pub fn tabs_panel(&mut self, cx: &mut Context<Self>) -> impl IntoElement {
        let (border, muted) = (cx.theme().border, cx.theme().muted_foreground);
        let selected = TABS.iter().position(|(t, _)| *t == self.tab).unwrap_or(0);
        let body: AnyElement = match self.tab {
            Tab::Meta => self.meta_tab(cx).into_any_element(),
            Tab::Sems => self.sems_tab(cx).into_any_element(),
            Tab::Record => self.record_tab(cx).into_any_element(),
            Tab::Latency => self.latency_tab(cx).into_any_element(),
            Tab::Snaps => self.snaps_tab(cx).into_any_element(),
            Tab::Tmux => self.tmux_tab(cx).into_any_element(),
            Tab::Daq => self.daq_tab(cx).into_any_element(),
            Tab::System => self.system_tab(cx).into_any_element(),
            Tab::Write => self.write_tab(cx).into_any_element(),
            Tab::Help => div().text_xs().font_family("monospace").children(HELP.lines().map(|l| div().child(l.to_string()))).into_any_element(),
        };
        let confirm = self.confirm.as_ref().map(|(m, _)| m.clone());
        div()
            .flex()
            .flex_col()
            .flex_none()
            .h(px(match self.tab {
                Tab::Latency => 340.,
                Tab::System => 420.,
                _ => 270.,
            }))
            .border_t_1()
            .border_color(border)
            .child(
                TabBar::new("tabs")
                    .small()
                    .selected_index(selected)
                    .on_click(cx.listener(|v, ix: &usize, _, cx| {
                        v.tab = TABS[*ix].0;
                        v.last_info = Instant::now() - Duration::from_secs(10);
                        cx.notify();
                    }))
                    .children(TABS.iter().map(|(_, name)| TabItem::new().label(*name))),
            )
            .child(div().id("tab-body").flex_1().min_h_0().overflow_y_scroll().p_2().text_sm().child(body))
            .child(match confirm {
                Some(m) => div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .px_2()
                    .py_1()
                    .bg(cx.theme().warning.opacity(0.2))
                    .child(div().flex_1().child(m))
                    .child(Button::new("yes").xsmall().primary().label("yes").on_click(cx.listener(|v, _, _, cx| {
                        if let Some((_, a)) = v.confirm.take() {
                            v.run_action(a);
                        }
                        cx.notify();
                    })))
                    .child(Button::new("no").xsmall().label("cancel").on_click(cx.listener(|v, _, _, cx| {
                        v.confirm = None;
                        v.say("cancelled");
                        cx.notify();
                    })))
                    .into_any_element(),
                None => div().px_2().pb_1().text_xs().text_color(muted).child(self.message.clone()).into_any_element(),
            })
    }

    fn kv(&self, k: String, v: String, muted: Hsla) -> impl IntoElement {
        div().flex().flex_row().gap_4().child(div().w(px(180.)).flex_none().text_color(muted).child(k)).child(div().child(v))
    }

    fn meta_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let muted = cx.theme().muted_foreground;
        if self.selected.is_none() {
            return div().text_color(muted).child("select a shared memory");
        }
        div().children(self.info.iter().map(|(k, v)| self.kv(k.clone(), v.clone(), muted)))
    }

    /// Every semaphore, as daoShmViewer: a box each, in two columns, the ones a reader
    /// holds in green with its PID and program.
    /// The System tab: a summary, the cores as load bars, the GPUs and the threads (pinned
    /// real-time ones preempted in red, sharing their core in amber), from libdaoSysInfo, read
    /// once a second while shown.
    fn system_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, fg, border) = (cx.theme().muted_foreground, cx.theme().foreground, cx.theme().border);
        let reading = &self.sys.reading;
        let summary = div().flex_1().text_xs().font_weight(FontWeight::BOLD).child(reading.summary.clone());
        if self.sys.unavailable() {
            return div().child(summary);
        }
        let this = cx.entity().downgrade();
        let controls = div()
            .flex()
            .flex_row()
            .gap_2()
            .items_center()
            .child(summary)
            .child(Button::new("sys-which").xsmall().label(format!("threads: {}", self.sys.which.name())).on_click(cx.listener(|v, _, _, cx| {
                v.sys.which = v.sys.which.next();
                v.sys.refresh();
                cx.notify();
            })))
            .child(Button::new("sys-save").xsmall().label("save").tooltip("the last reading as JSON in $DAODATA (or here): every thread with its note").on_click(cx.listener(|v, _, _, cx| {
                let m = match v.sys.save() {
                    Ok(path) => format!("saved {path}"),
                    Err(e) => format!("not saved: {e}"),
                };
                v.say(m);
                cx.notify();
            })))
            .child(Checkbox::new("sys-kernel").xsmall().label("kernel").checked(self.sys.kernel).tooltip("the kernel's threads too").on_click(move |on, _, cx| {
                let on = *on;
                let _ = this.update(cx, |v, cx| {
                    v.sys.kernel = on;
                    v.sys.refresh();
                    cx.notify();
                });
            }));

        // the cores, column by column: as many rows as needed for at most 6 columns, at least 4
        let cores = &reading.cores;
        let rows = cores.len().div_ceil(6).max(4).max(1);
        let core = |c: &sysinfo::Core| {
            let mark = if c.isolated != 0 { "i" } else if c.nohz != 0 { "n" } else { "" };
            let load = if c.online != 0 { c.load.clamp(0.0, 100.0) } else { 0.0 };
            div()
                .flex()
                .flex_row()
                .items_center()
                .gap_1()
                .h(px(15.))
                .text_xs()
                .font_family("monospace")
                .child(div().w(px(36.)).flex_none().text_color(if c.isolated != 0 { cx.theme().primary } else { fg }).child(format!("{:>3} {}", c.id, mark)))
                .child(
                    div()
                        .flex_1()
                        .h(px(9.))
                        .rounded_sm()
                        .bg(cx.theme().muted)
                        .child(div().h_full().rounded_sm().w(relative(load / 100.0)).bg(load_color(load))),
                )
                .child(div().w(px(40.)).flex_none().text_right().text_color(if c.online != 0 { fg } else { muted }).child(if c.online != 0 {
                    format!("{:.0}%", c.load)
                } else {
                    "off".into()
                }))
        };
        let bars = div().flex().flex_row().gap_4().children(cores.chunks(rows).map(|col| div().flex().flex_col().flex_1().children(col.iter().map(core))));

        // the GPUs
        let gpus = div().flex().flex_col().children(reading.gpus.iter().map(|g| {
            let num = |v: f32| if v < 0.0 { "?".to_string() } else { format!("{v:.0}") };
            let power = if g.power < 0 { "?".to_string() } else { format!("{:.0} W", g.power as f32 / 1000.0) };
            let temp = if g.temperature < 0 { "?".to_string() } else { format!("{} °C", g.temperature) };
            div()
                .flex()
                .flex_row()
                .gap_2()
                .text_xs()
                .child(div().font_weight(FontWeight::BOLD).child(format!("GPU {} {}", g.index, g.name())))
                .child(div().text_color(load_color(g.util.max(0.0))).child(format!("{}%", num(g.util))))
                .child(div().text_color(muted).child(format!(
                    "mem {} / {} MiB · {} · SM {} MHz · {} · {}",
                    g.mem_used >> 20,
                    g.mem_total >> 20,
                    temp,
                    num(g.sm_clock as f32),
                    power,
                    g.throttle_text()
                )))
        }));

        // the threads, busiest first, in fixed-width columns
        const WIDTHS: [f32; 11] = [64., 64., 120., 120., 36., 96., 52., 36., 52., 56., 260.];
        let row = |cells: Vec<String>, color: Hsla, bold: bool| {
            div()
                .flex()
                .flex_row()
                .h(px(16.))
                .text_xs()
                .font_family("monospace")
                .text_color(color)
                .when(bold, |d| d.font_weight(FontWeight::BOLD))
                .children(cells.into_iter().zip(WIDTHS).map(|(c, w)| div().w(px(w)).flex_none().truncate().child(c)))
        };
        let header = row(
            ["PID", "TID", "process", "thread", "core", "may run on", "policy", "prio", "load %", "invol/s", "note"].iter().map(|s| s.to_string()).collect(),
            muted,
            true,
        );
        let red = Hsla::from(rgb(0xe5534b));
        let amber = Hsla::from(rgb(0xd4a72c));
        let lines = reading.threads.iter().take(400).map(|t| {
            let (color, note) = match reading.notes.get(&t.tid) {
                Some((Level::Error, n)) => (red, n.clone()),
                Some((Level::Warning, n)) => (amber, n.clone()),
                None => (fg, String::new()),
            };
            row(
                vec![
                    t.pid.to_string(),
                    t.tid.to_string(),
                    t.process(),
                    t.name(),
                    t.cpu.to_string(),
                    if t.isolated != 0 { format!("{} (isol)", t.affinity()) } else { t.affinity() },
                    t.policy_name().to_string(),
                    t.prio().to_string(),
                    format!("{:.1}", t.load),
                    format!("{:.1}", t.nivcsw_rate),
                    note,
                ],
                color,
                false,
            )
        });
        div()
            .flex()
            .flex_col()
            .gap_2()
            .child(controls)
            .child(bars)
            .child(gpus)
            .child(div().flex().flex_col().border_t_1().border_color(border).pt_1().child(header).children(lines))
    }

    fn sems_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, border) = (cx.theme().muted_foreground, cx.theme().border);
        if self.selected.is_none() {
            return div().text_color(muted).child("select a shared memory");
        }
        let Some(users) = &self.sems else {
            return div().text_color(muted).child("the semaphores' readers are not visible on this system");
        };
        let n = self.nsem.max(users.iter().map(|(s, _)| s + 1).max().unwrap_or(0));
        let used = users.len();
        let green = rgb(0x22c55e);
        let cell = |i: usize| {
            let who = users.iter().find(|(s, _)| *s == i).map(|(_, p)| p);
            let text = match who {
                None => "free".to_string(),
                Some(p) if p.is_empty() => "in use · process not visible".to_string(),
                Some(p) => {
                    let list = p.iter().map(|(pid, cmd)| format!("PID {pid} · {}", short_command(cmd))).collect::<Vec<_>>();
                    format!("in use · {}", list.join(", "))
                }
            };
            let is_used = who.is_some();
            div()
                .flex()
                .flex_row()
                .items_center()
                .gap_2()
                .h(px(20.))
                .px_2()
                .text_xs()
                .rounded_sm()
                .border_1()
                .border_color(if is_used { Hsla::from(green) } else { border })
                .when(is_used, |d| d.bg(Hsla::from(green).opacity(0.25)))
                .child(div().w(px(18.)).flex_none().font_weight(FontWeight::BOLD).text_color(if is_used { cx.theme().foreground } else { muted }).child(i.to_string()))
                .child(div().truncate().text_color(if is_used { cx.theme().foreground } else { muted }).child(text))
        };
        let half = n.div_ceil(2);
        div()
            .flex()
            .flex_col()
            .gap_1()
            .child(
                div()
                    .text_xs()
                    .font_weight(FontWeight::BOLD)
                    .child(format!("{n} semaphores: {used} in use, {} free", n.saturating_sub(used))),
            )
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_4()
                    .child(div().flex().flex_col().flex_1().gap(px(3.)).children((0..half).map(cell)))
                    .child(div().flex().flex_col().flex_1().gap(px(3.)).children((half..n).map(cell))),
            )
    }

    fn record_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let muted = cx.theme().muted_foreground;
        let (busy, status) = match &self.rec {
            None => (false, "nothing recorded yet".to_string()),
            Some(r) => {
                let g = r.lock().unwrap();
                let st = match &g.state {
                    RecState::Recording => format!("recording {}: {}/{} frames", base(&g.path), g.done, g.n),
                    RecState::Done => format!(
                        "{}: {} frames in {:.2} s, {} missed (gaps in cnt0)",
                        base(&g.path),
                        g.cnt0.len(),
                        g.secs,
                        g.gaps
                    ),
                    RecState::Failed(e) => format!("failed: {e}"),
                };
                (g.state == RecState::Recording, st)
            }
        };
        let done = self.rec.as_ref().map(|r| r.lock().unwrap().state == RecState::Done).unwrap_or(false);
        div()
            .flex()
            .flex_col()
            .gap_2()
            .child(div().text_color(muted).child("N consecutive frames of the selected SHM, each with its cnt0, cnt2 and timestamp"))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(div().w(px(120.)).child(Input::new(&self.rec_n).small()))
                    .child(Button::new("rec").small().primary().label("record").disabled(busy).on_click(cx.listener(
                        |v, _, window, cx| {
                            let n = v.text(&v.rec_n, cx).parse::<usize>().ok().filter(|n| *n > 0);
                            match (n, v.selected.clone()) {
                                (Some(n), Some(p)) => {
                                    v.rec = Some(tools::record_start(p, n, 5.0));
                                    v.rec_file.update(cx, |s, cx| s.set_value("", window, cx));
                                }
                                (None, _) => v.say("frames: a number > 0"),
                                (_, None) => v.say("select an SHM"),
                            }
                            cx.notify();
                        },
                    )))
                    .child(Button::new("cancel").small().label("cancel").disabled(!busy).on_click(cx.listener(|v, _, _, cx| {
                        if let Some(r) = &v.rec {
                            r.lock().unwrap().cancel = true;
                        }
                        cx.notify();
                    }))),
            )
            .child(status)
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(div().flex_1().child(Input::new(&self.rec_file).small()))
                    .child(Button::new("recsave").small().label("save").disabled(!done).on_click(cx.listener(|v, _, _, cx| {
                        let file = PathBuf::from(expand(&v.text(&v.rec_file, cx)));
                        let r = v.rec.clone();
                        let res = match r {
                            Some(r) => tools::record_save(&r.lock().unwrap(), &file),
                            None => Err("nothing recorded".into()),
                        };
                        match res {
                            Ok(()) => v.say(format!("saved {}", file.display())),
                            Err(e) => v.say(e),
                        }
                        cx.notify();
                    }))),
            )
    }

    /// As daoShmViewer's SHM Latency tab: the two SHMs, the window, start / stop, the
    /// tmux session, AVG / RMS / n, the values as dots (AVG solid, ±RMS dashed) and their
    /// histogram.
    fn latency_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, active, border) = (cx.theme().muted_foreground, cx.theme().list_active, cx.theme().border);
        let path = |p: &Option<PathBuf>| p.as_ref().map(|p| p.display().to_string()).unwrap_or_else(|| "-".into());
        let shm_row = |label: &'static str, id: &'static str, p: String, which: u8| {
            div()
                .flex()
                .flex_row()
                .gap_2()
                .items_center()
                .child(div().w(px(110.)).flex_none().text_color(muted).child(label))
                .child(div().flex_1().min_w_0().px_2().border_1().border_color(border).rounded_sm().truncate().child(p))
                .child(Button::new(id).xsmall().label("Set from selection").on_click(cx.listener(move |v, _, _, cx| {
                    if which == 1 {
                        v.lat_a = v.selected.clone();
                    } else {
                        v.lat_b = v.selected.clone();
                    }
                    cx.notify();
                })))
        };
        let session = self.lat_sessions.get(self.lat_sel).cloned();
        let header = div()
            .flex()
            .flex_col()
            .gap_1()
            .text_xs()
            .child(shm_row("SHM 1 (start)", "lata", path(&self.lat_a), 1))
            .child(shm_row("SHM 2 (end)", "latb", path(&self.lat_b), 2))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(div().w(px(110.)).flex_none().text_color(muted).child("window (-n)"))
                    .child(div().w(px(100.)).child(Input::new(&self.lat_n).xsmall()))
                    .child(Button::new("latstart").xsmall().primary().label("Start").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            let n = v.text(&v.lat_n, cx).parse::<u32>().ok().filter(|n| *n >= 2);
                            match (v.lat_a.clone(), v.lat_b.clone(), n) {
                                (Some(a), Some(b), Some(n)) => match tools::latency_start(&v.reg.dirs[0], &a, &b, n) {
                                    Ok(s) => {
                                        v.say(format!("started {s}"));
                                        v.lat_sel = 0;
                                    }
                                    Err(e) => v.say(e),
                                },
                                (_, _, None) => v.say("window: a number >= 2"),
                                _ => v.say("set SHM 1 and SHM 2: select them in the list, then Set from selection"),
                            }
                            v.last_lat = Instant::now() - Duration::from_secs(10);
                        }
                        cx.notify();
                    })))
                    .child(Button::new("latstop").xsmall().label("Stop").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            if let Some(n) = v.lat_sessions.get(v.lat_sel).cloned() {
                                v.ask(format!("stop {n}?"), Action::LatencyStop(n));
                            }
                        }
                        cx.notify();
                    })))
                    .child(Button::new("latshow").xsmall().label("show the array").on_click(cx.listener(|v, _, _, cx| {
                        if let Some(p) = v.lat_data.as_ref().map(|d| d.array.clone()) {
                            v.reg.scan();
                            v.select(Some(p));
                        }
                        cx.notify();
                    })))
                    // several measurements running: pick the one shown
                    .children(self.lat_sessions.iter().enumerate().filter(|_| self.lat_sessions.len() > 1).map(|(i, s)| {
                        div()
                            .id(("lat", i))
                            .px_1()
                            .cursor_pointer()
                            .rounded_sm()
                            .when(i == self.lat_sel, |d| d.bg(active))
                            .on_click(cx.listener(move |v, _, _, cx| {
                                v.lat_sel = i;
                                v.last_lat = Instant::now() - Duration::from_secs(10);
                                cx.notify();
                            }))
                            .child(s.trim_start_matches(tools::LAT_PREFIX).to_string())
                    })),
            )
            .child(div().text_color(muted).child(match &session {
                Some(name) => {
                    let meas = tools::latency_meas(&self.reg.dirs, name);
                    let n = self.lat_data.as_ref().map(|d| d.pop).unwrap_or(0);
                    format!(
                        "tmux session: {name}  (cmd: daoTimeDiff -S {} {} {} -n {n} -L)",
                        path(&self.lat_a),
                        path(&self.lat_b),
                        meas.display()
                    )
                }
                None => "no measurement running".into(),
            }));
        let body: AnyElement = match &self.lat_data {
            Some(d) => {
                let n = d.values.len();
                let st = stats(&d.values);
                let (avg, rms) = (d.avg, d.rms);
                // the dots' range: the values and AVG ± RMS, 5 % margins
                let (mut lo, mut hi) = (st.min.min(avg - rms), st.max.max(avg + rms));
                if !(hi > lo) {
                    (lo, hi) = (lo - 1.0, hi + 1.0);
                }
                let pad = (hi - lo) * 0.05;
                let yr = (lo - pad, hi + pad);
                let xr = (0.0, (n.max(2) - 1) as f64);
                let values = d.values.clone();
                let blue = Hsla::from(rgb(0x4a9eff));
                let green = Hsla::from(rgb(0x55dd55));
                let dots = axes_plot(xr, yr, "", "latency (µs)", border, muted, move |window, b| {
                    let at = |i: usize, v: f64| {
                        point(
                            b.origin.x + b.size.width * ((i as f64 - xr.0) / (xr.1 - xr.0)) as f32,
                            b.origin.y + b.size.height * (1.0 - ((v - yr.0) / (yr.1 - yr.0)) as f32),
                        )
                    };
                    let hline = |window: &mut Window, v: f64, dashed: bool| {
                        let y = at(0, v).y;
                        let (x0, x1) = (b.origin.x, b.origin.x + b.size.width);
                        let step = if dashed { px(6.) } else { b.size.width };
                        let mut x = x0;
                        while x < x1 {
                            let end = if dashed { (x + px(4.)).min(x1) } else { x1 };
                            window.paint_quad(fill(Bounds::new(point(x, y), size(end - x, px(1.))), green));
                            x += step;
                        }
                    };
                    hline(window, avg, false);
                    hline(window, avg + rms, true);
                    hline(window, avg - rms, true);
                    let stride = (values.len() / 5000).max(1);
                    for (i, v) in values.iter().enumerate().step_by(stride) {
                        if v.is_finite() {
                            let p = at(i, *v);
                            window.paint_quad(fill(Bounds::new(point(p.x - px(2.), p.y - px(2.)), size(px(4.), px(4.))), blue).corner_radii(px(2.)));
                        }
                    }
                });
                // the histogram: clip(n / 2, 5, 40) bins over the values
                let nbins = (n / 2).clamp(5, 40);
                let (hlo, hhi) = if st.max > st.min { (st.min, st.max) } else { (st.min - 1.0, st.max + 1.0) };
                let mut counts = vec![0usize; nbins];
                for v in d.values.iter().filter(|v| v.is_finite()) {
                    let k = (((v - hlo) / (hhi - hlo)) * nbins as f64) as usize;
                    counts[k.min(nbins - 1)] += 1;
                }
                let cmax = (*counts.iter().max().unwrap_or(&1)).max(1) as f64;
                let hist = axes_plot((hlo, hhi), (0.0, cmax * 1.05), "latency (µs)", "count", border, muted, move |window, b| {
                    let w = b.size.width / nbins as f32;
                    for (k, c) in counts.iter().enumerate() {
                        let h = b.size.height * (*c as f64 / (cmax * 1.05)) as f32;
                        let r = Bounds::new(point(b.origin.x + w * k as f32, b.origin.y + b.size.height - h), size(w, h));
                        window.paint_quad(fill(r, blue.opacity(0.5)));
                        window.paint_quad(outline(r, blue, BorderStyle::default()));
                    }
                });
                div()
                    .flex()
                    .flex_col()
                    .gap_1()
                    .child(div().text_xs().child(format!(
                        "AVG: {:9.3} us   RMS: {:9.3} us   n: {}/{}",
                        avg, rms, n, d.pop
                    )))
                    .child(
                        div()
                            .flex()
                            .flex_row()
                            .gap_4()
                            .h(px(140.))
                            .child(div().flex_1().h_full().child(dots))
                            .child(div().flex_1().h_full().child(hist)),
                    )
                    .into_any_element()
            }
            None => div().text_color(muted).text_xs().child("start a measurement: SHM 1, SHM 2, then Start (\"write\" ticked)").into_any_element(),
        };
        div().flex().flex_col().gap_2().child(header).child(body)
    }

    fn snaps_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, active) = (cx.theme().muted_foreground, cx.theme().list_active);
        div()
            .flex()
            .flex_col()
            .gap_1()
            .child(div().text_color(muted).child(format!("daoSnapshot.py files in {}", self.snapdir.display())))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(div().w(px(300.)).child(Input::new(&self.snap_name).small()))
                    .child(Button::new("snapc").xsmall().primary().label("create").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            let t = v.text(&v.snap_name, cx);
                            let name = if t.is_empty() { format!("snapshot_{}", stamp()) } else { t };
                            if !tools::valid_name(&name) {
                                v.say("snapshot name: letters, digits, _ - . only");
                            } else {
                                v.snap_busy = Some(format!("daoSnapshot.py create {name}…"));
                                tools::snapshot_run("create", v.snapdir.clone(), name, v.snap_result.clone());
                            }
                        }
                        cx.notify();
                    })))
                    .child(Button::new("snapl").xsmall().label("load selected").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            if let Some(n) = v.snaps.get(v.snap_sel).map(|s| s.name.clone()) {
                                v.ask(
                                    format!("load {n}? it recreates every SHM saved in it (overwriting the current ones) and restarts the tmux sessions' commands"),
                                    Action::SnapLoad(n),
                                );
                            }
                        }
                        cx.notify();
                    })))
                    .when_some(self.snap_busy.clone(), |d, b| d.child(div().text_color(muted).child(b))),
            )
            .children(self.snaps.iter().enumerate().map(|(i, s)| {
                div()
                    .id(("snap", i))
                    .flex()
                    .flex_row()
                    .gap_4()
                    .px_1()
                    .cursor_pointer()
                    .when(i == self.snap_sel, |d| d.bg(active))
                    .on_click(cx.listener(move |v, _, _, cx| {
                        v.snap_sel = i;
                        cx.notify();
                    }))
                    .child(div().w(px(300.)).child(s.name.clone()))
                    .child(div().w(px(100.)).text_color(muted).child(format!("{:.1} MB", s.bytes as f64 / 1e6)))
                    .child(div().text_color(muted).child(fmt_time(s.mtime)))
            }))
    }

    fn tmux_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, active) = (cx.theme().muted_foreground, cx.theme().list_active);
        let sel = self.sessions.get(self.tmux_sel).map(|s| s.name.clone());
        div()
            .flex()
            .flex_row()
            .gap_4()
            .child(
                div().flex().flex_col().w(px(260.)).flex_none().children(self.sessions.iter().enumerate().map(|(i, s)| {
                    div()
                        .id(("tmux", i))
                        .px_1()
                        .cursor_pointer()
                        .when(i == self.tmux_sel, |d| d.bg(active))
                        .on_click(cx.listener(move |v, _, _, cx| {
                            v.tmux_sel = i;
                            v.last_tmux = Instant::now() - Duration::from_secs(10);
                            cx.notify();
                        }))
                        .child(format!("{}{}", s.name, if s.attached { " (attached)" } else { "" }))
                })),
            )
            .child(
                div()
                    .flex()
                    .flex_col()
                    .flex_1()
                    .min_w_0()
                    .gap_1()
                    .when_some(sel, |d, name| {
                        d.child(
                            div().flex().flex_row().gap_2().items_center()
                                .child(div().text_color(muted).child(format!("tmux attach -t {name}")))
                                .child(Button::new("attach").xsmall().label("open in a terminal").on_click(cx.listener(
                                    move |v, _, _, cx| {
                                        let r = std::process::Command::new("x-terminal-emulator")
                                            .args(["-e", "tmux", "attach", "-t", &name])
                                            .spawn();
                                        if let Err(e) = r {
                                            v.say(format!("x-terminal-emulator: {e} (run: tmux attach -t {name})"));
                                        }
                                        cx.notify();
                                    },
                                ))),
                        )
                    })
                    .child(
                        div().text_xs().font_family("monospace").children(
                            self.tmux_text.lines().rev().take(200).collect::<Vec<_>>().into_iter().rev().map(|l| div().child(l.to_string())),
                        ),
                    ),
            )
    }

    fn daq_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let (muted, active) = (cx.theme().muted_foreground, cx.theme().list_active);
        let (state, err) = self.daq_state.lock().unwrap().clone();
        let src = self.daq.sources.get(self.daq_sel);
        let fields: Vec<(usize, String, String)> = match src {
            Some(s) if s.is_smem() => tools::SMEM_KEYS
                .iter()
                .enumerate()
                .map(|(i, k)| (i, k.to_string(), s.get(k).unwrap_or("").to_string()))
                .collect(),
            _ => Vec::new(),
        };
        let b = |id: &'static str, l: &'static str| Button::new(id).xsmall().label(l);
        div()
            .flex()
            .flex_col()
            .gap_1()
            .child(format!(
                "DAQ server: {}{}",
                state.unwrap_or_else(|| "?".into()),
                if err.is_empty() { String::new() } else { format!("  ({err})") }
            ))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(b("daqadd", "add selected SHM").on_click(cx.listener(|v, _, _, cx| {
                        if let Some(p) = v.selected.clone() {
                            let s = DaqSource::smem(&p);
                            if !v.daq.sources.iter().any(|x| x.uri == s.uri) {
                                v.daq.sources.push(s);
                                v.daq_sel = v.daq.sources.len() - 1;
                            }
                        }
                        cx.notify();
                    })))
                    .child(div().w(px(260.)).child(Input::new(&self.daq_file).small()))
                    .child(b("daqfile", "add file").on_click(cx.listener(|v, _, _, cx| {
                        let f = v.text(&v.daq_file, cx);
                        if !f.starts_with('/') {
                            v.say("an absolute path");
                        } else {
                            let s = DaqSource::file(&f);
                            if !v.daq.sources.iter().any(|x| x.uri == s.uri) {
                                v.daq.sources.push(s);
                            }
                        }
                        cx.notify();
                    })))
                    .child(b("daqdel", "remove").on_click(cx.listener(|v, _, _, cx| {
                        if v.daq_sel < v.daq.sources.len() {
                            v.daq.sources.remove(v.daq_sel);
                            v.daq_sel = v.daq_sel.min(v.daq.sources.len().saturating_sub(1));
                        }
                        cx.notify();
                    })))
                    .child(div().w(px(220.)).child(Input::new(&self.daq_root).small()))
                    .child(b("daqroot", "set root").on_click(cx.listener(|v, _, _, cx| {
                        v.daq.root = v.text(&v.daq_root, cx);
                        v.say(format!("root storage {}", v.daq.root));
                        cx.notify();
                    }))),
            )
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_4()
                    .child(div().flex().flex_col().w(px(420.)).flex_none().children(self.daq.sources.iter().enumerate().map(|(i, s)| {
                        div()
                            .id(("daqsrc", i))
                            .px_1()
                            .cursor_pointer()
                            .when(i == self.daq_sel, |d| d.bg(active))
                            .on_click(cx.listener(move |v, _, _, cx| {
                                v.daq_sel = i;
                                v.daq_field = 0;
                                cx.notify();
                            }))
                            .child(s.uri.clone())
                    })))
                    .child(
                        div()
                            .flex()
                            .flex_col()
                            .gap_1()
                            .children(fields.into_iter().map(|(i, k, val)| {
                                let boolean = k == "metadata_only" || k == "eager_start";
                                let shown = if val.is_empty() { "(unset)".to_string() } else { val.clone() };
                                div()
                                    .id(("daqf", i))
                                    .flex()
                                    .flex_row()
                                    .gap_2()
                                    .px_1()
                                    .cursor_pointer()
                                    .when(i == self.daq_field, |d| d.bg(active))
                                    .on_click(cx.listener(move |v, _, window, cx| {
                                        v.daq_field = i;
                                        let key = tools::SMEM_KEYS[i];
                                        if let Some(s) = v.daq.sources.get_mut(v.daq_sel) {
                                            if boolean {
                                                let cur = s.get(key).map(|x| x == "true").unwrap_or(key == "eager_start");
                                                s.set(key, Some((!cur).to_string()));
                                            } else {
                                                let cur = s.get(key).unwrap_or("").to_string();
                                                v.daq_value.update(cx, |st, cx| st.set_value(cur, window, cx));
                                            }
                                        }
                                        cx.notify();
                                    }))
                                    .child(div().w(px(120.)).text_color(muted).child(k))
                                    .child(shown)
                            }))
                            .when(src.map(|s| s.is_smem()).unwrap_or(false), |d| {
                                d.child(
                                    div()
                                        .flex()
                                        .flex_row()
                                        .gap_2()
                                        .child(div().w(px(200.)).child(Input::new(&self.daq_value).small()))
                                        .child(b("daqset", "set field").on_click(cx.listener(|v, _, _, cx| {
                                            let key = tools::SMEM_KEYS[v.daq_field];
                                            let val = v.text(&v.daq_value, cx);
                                            let r = match v.daq.sources.get_mut(v.daq_sel) {
                                                None => Err("no source".to_string()),
                                                Some(s) if val.is_empty() => {
                                                    s.set(key, None);
                                                    Ok(())
                                                }
                                                Some(_) if key != "format" && val.parse::<i64>().is_err() => {
                                                    Err(format!("{key}: a whole number (empty: unset)"))
                                                }
                                                Some(s) => {
                                                    s.set(key, Some(val));
                                                    Ok(())
                                                }
                                            };
                                            if let Err(e) = r {
                                                v.say(e);
                                            }
                                            cx.notify();
                                        }))),
                                )
                            }),
                    ),
            )
            .child(
                div()
                    .flex()
                    .flex_row()
                    .gap_2()
                    .items_center()
                    .child(div().w(px(360.)).child(Input::new(&self.daq_io).small()))
                    .child(b("daqexp", "export").on_click(cx.listener(|v, _, _, cx| {
                        let f = PathBuf::from(expand(&v.text(&v.daq_io, cx)));
                        match std::fs::write(&f, v.daq.to_yaml()) {
                            Ok(()) => v.say(format!("exported {}", f.display())),
                            Err(e) => v.say(format!("{}: {e}", f.display())),
                        }
                        cx.notify();
                    })))
                    .child(b("daqimp", "import").on_click(cx.listener(|v, _, _, cx| {
                        let f = PathBuf::from(expand(&v.text(&v.daq_io, cx)));
                        match std::fs::read_to_string(&f).map_err(|e| e.to_string()).and_then(|t| DaqConfig::from_yaml(&t)) {
                            Ok(c) => {
                                v.daq = c;
                                v.daq_sel = 0;
                                v.say(format!("imported {}: {} sources", f.display(), v.daq.sources.len()));
                            }
                            Err(e) => v.say(format!("{}: {e}", f.display())),
                        }
                        cx.notify();
                    })))
                    .child(Button::new("daqgo").xsmall().primary().label("start / finish").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            let state = v.daq_state.lock().unwrap().0.clone();
                            if state.as_deref() == Some("Acquiring") {
                                v.ask("finish the DAQ session?".into(), Action::DaqFinish);
                            } else if v.daq.sources.is_empty() {
                                v.say("no source: add the selected SHM or a file");
                            } else {
                                v.ask(format!("start a DAQ session with {} sources?", v.daq.sources.len()), Action::DaqStart);
                            }
                        }
                        cx.notify();
                    })))
                    .child(b("daqrec", "recover").on_click(cx.listener(|v, _, _, cx| {
                        if v.need_write() {
                            v.ask("recover the DAQ server?".into(), Action::DaqRecover);
                        }
                        cx.notify();
                    }))),
            )
    }

    fn write_tab(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let muted = cx.theme().muted_foreground;
        let allow = div().flex().flex_row().gap_2().items_center().child(self.write_box("wallow", "allow writes", cx)).child(
            div().text_color(muted).child(if self.write {
                "(as --write; untick: read-only again)"
            } else {
                "to set, randomise, edit or load the SHMs and create new ones (as --write)"
            }),
        );
        if !self.write {
            return div().flex().flex_col().gap_2().child(allow);
        }
        let cursor = match (self.cursor, self.cursor_value()) {
            (Some((r, c)), Some(v)) => format!("picked pixel [{r}, {c}] = {}", fmt_value(v)),
            _ => "no pixel picked: click one in the image or the table (or double-click a table cell to edit it)".into(),
        };
        let row = |label: &'static str| div().flex().flex_row().gap_2().items_center().child(div().w(px(70.)).text_color(muted).child(label));
        let act = |what: &'static str| {
            cx.listener(move |v: &mut Viewer, _: &ClickEvent, _: &mut Window, cx: &mut Context<Viewer>| {
                if let Err(e) = v.write_values(what, cx) {
                    v.say(e);
                }
                cx.notify();
            })
        };
        div()
            .flex()
            .flex_col()
            .gap_2()
            .child(allow)
            .child(div().text_color(muted).child(format!(
                "the selected SHM ({}), through libdao: cnt0, timestamp and semaphores as any writer",
                self.selected.as_ref().map(|p| base(p)).unwrap_or_else(|| "none".into())
            )))
            .child(
                row("value")
                    .child(div().w(px(160.)).child(Input::new(&self.w_value).small()))
                    .child(Button::new("wedit").xsmall().label("edit picked pixel").on_click(act("edit")))
                    .child(Button::new("wset").xsmall().label("set every element").on_click(act("set")))
                    .child(div().text_color(muted).child(cursor)),
            )
            .child(
                row("random")
                    .child(div().w(px(160.)).child(Input::new(&self.w_random).small()))
                    .child(Button::new("wrand").xsmall().label("fill with random values").on_click(act("random"))),
            )
            .child(
                row(".npy")
                    .child(div().w(px(360.)).child(Input::new(&self.w_npy).small()))
                    .child(Button::new("wnpy").xsmall().label("load into the SHM").on_click(act("npy"))),
            )
            .child(
                row("create")
                    .child(div().w(px(360.)).child(Input::new(&self.w_create).small()))
                    .child(Button::new("wcreate").xsmall().label(format!("create in {}", self.reg.dirs[0].display())).on_click(
                        cx.listener(|v, _, _, cx| {
                            if let Err(e) = v.create_shm(cx) {
                                v.say(e);
                            }
                            cx.notify();
                        }),
                    )),
            )
    }
}

/// Round tick values over a range: 1, 2 or 5 times a power of ten, about `want` of them.
fn ticks(lo: f64, hi: f64, want: usize) -> Vec<f64> {
    if !(hi > lo) || !lo.is_finite() || !hi.is_finite() {
        return Vec::new();
    }
    let raw = (hi - lo) / want.max(1) as f64;
    let mag = 10f64.powf(raw.log10().floor());
    let step = [1.0, 2.0, 5.0, 10.0].iter().map(|m| m * mag).find(|s| *s >= raw).unwrap_or(10.0 * mag);
    let mut t = (lo / step).ceil() * step;
    let mut out = Vec::new();
    while t <= hi + step * 1e-9 {
        out.push(if t.abs() < step * 1e-9 { 0.0 } else { t });
        t += step;
    }
    out
}

fn tick_label(v: f64) -> String {
    if v == v.trunc() && v.abs() < 1e7 {
        format!("{}", v as i64)
    } else {
        format!("{:.3}", v).trim_end_matches('0').trim_end_matches('.').to_string()
    }
}

/// A plot with axes: ticks and their values on the left and below, an axis title for
/// each; `paint` draws in the plot area (its bounds given).
fn axes_plot(
    xr: (f64, f64),
    yr: (f64, f64),
    xlabel: &'static str,
    ylabel: &'static str,
    border: Hsla,
    muted: Hsla,
    paint: impl Fn(&mut Window, Bounds<Pixels>) + 'static,
) -> impl IntoElement {
    const LEFT: f32 = 44.0;
    const BOTTOM: f32 = 30.0;
    const TOP: f32 = 16.0; // the y axis title, above the plot
    let (xt, yt) = (ticks(xr.0, xr.1, 6), ticks(yr.0, yr.1, 4));
    let fx = move |v: f64| ((v - xr.0) / (xr.1 - xr.0)) as f32;
    let fy = move |v: f64| 1.0 - ((v - yr.0) / (yr.1 - yr.0)) as f32;
    let (xt2, yt2) = (xt.clone(), yt.clone());
    div()
        .size_full()
        .relative()
        .text_xs()
        .text_color(muted)
        // the plot area
        .child(
            div().absolute().top(px(TOP)).right_1().bottom(px(BOTTOM)).left(px(LEFT)).child(
                canvas(
                    |b, _, _| b,
                    move |_, b, window, _| {
                        for t in &yt2 {
                            let y = b.origin.y + b.size.height * fy(*t);
                            window.paint_quad(fill(Bounds::new(point(b.origin.x, y), size(b.size.width, px(1.))), border.opacity(0.4)));
                        }
                        let _ = &xt2;
                        window.paint_quad(outline(b, border, BorderStyle::default()));
                        paint(window, b);
                    },
                )
                .size_full(),
            ),
        )
        // y tick values and title
        .child(
            div()
                .absolute()
                .top(px(TOP))
                .bottom(px(BOTTOM))
                .left_0()
                .w(px(LEFT - 4.0))
                .children(yt.iter().map(|t| {
                    div().absolute().right_0().top(relative(fy(*t))).mt(px(-7.)).child(tick_label(*t))
                })),
        )
        .when(!ylabel.is_empty(), |d| d.child(div().absolute().left_0().top_0().child(ylabel)))
        // x tick values and title
        .child(
            div()
                .absolute()
                .left(px(LEFT))
                .right_1()
                .bottom(px(BOTTOM - 16.0))
                .h(px(14.))
                .children(xt.iter().map(|t| div().absolute().left(relative(fx(*t))).ml(px(-8.)).child(tick_label(*t)))),
        )
        .when(!xlabel.is_empty(), |d| {
            d.child(div().absolute().bottom_0().left(px(LEFT)).right_1().flex().justify_center().child(xlabel))
        })
}

/// The colour of a load: green, amber above 60 %, red above 90 %.
fn load_color(load: f32) -> Hsla {
    if load > 90.0 {
        Hsla::from(rgb(0xe5534b))
    } else if load > 60.0 {
        Hsla::from(rgb(0xd4a72c))
    } else {
        Hsla::from(rgb(0x3fae63))
    }
}
