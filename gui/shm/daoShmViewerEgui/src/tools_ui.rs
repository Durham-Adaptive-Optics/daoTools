//! The tabs below the view: metadata, semaphores, quick record, SHM-to-SHM latency,
//! snapshots, tmux sessions, DAQ, writes (--write) and help. The shared tools
//! (daoShmCore: tools.rs, dao.rs) do the work, as in daoShmTui's tabs.rs; confirmations in a
//! bar (yes / cancel). The same
//! tabs as daoShmViewerGpui's.

use std::path::PathBuf;
use std::time::{Duration, Instant};

use eframe::egui::{self, Color32, RichText, Sense, Stroke, StrokeKind, Ui};

use crate::dao::Dao;
use crate::plot;
use crate::shm::{now_epoch, DType, Part};
use crate::sysinfo::{self, Level};
use crate::tools::{self, DaqConfig, DaqSource, RecState};
use crate::view::{base, fmt_value, small, stats, Viewer};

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
write (the toolbar box, or --write): set, random, edit a value, load a .npy, create an SHM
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
    match s.trim().strip_prefix("~/") {
        Some(rest) => format!("{}/{}", std::env::var("HOME").unwrap_or_default(), rest),
        None => s.trim().to_string(),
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

/// A single-line text field of a given width.
fn field(ui: &mut Ui, text: &mut String, hint: &str, width: f32) -> egui::Response {
    ui.add(egui::TextEdit::singleline(text).hint_text(hint).desired_width(width))
}

fn primary(ui: &mut Ui, label: &str, enabled: bool) -> egui::Response {
    ui.add_enabled(enabled, egui::Button::new(RichText::new(label).small().strong()))
}

fn label(ui: &mut Ui, text: &str, width: f32, muted: Color32) {
    ui.add_sized([width, 18.0], egui::Label::new(RichText::new(text).small().color(muted)));
}

impl Viewer {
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
    /// What the open tab needs refreshed.
    pub fn tools_tick(&mut self) {
        let done = self.snap_result.lock().unwrap().take();
        if let Some(m) = done {
            self.snap_busy = None;
            self.say(m);
            self.last_snaps = Instant::now() - Duration::from_secs(10);
            self.reg.scan();
        }
        if let Some(r) = &self.rec {
            let g = r.lock().unwrap();
            if g.state == RecState::Done && self.rec_file.is_empty() {
                self.rec_file = format!(
                    "{}/{}_{}_{}frames.npy",
                    std::env::var("DAODATA").unwrap_or_else(|_| ".".into()),
                    base(&g.path),
                    stamp(),
                    g.cnt0.len()
                );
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
            }
            Tab::Snaps if self.last_snaps.elapsed() >= Duration::from_secs(2) => {
                self.last_snaps = Instant::now();
                self.snaps = tools::snapshots(&self.snapdir);
                self.snap_sel = self.snap_sel.min(self.snaps.len().saturating_sub(1));
            }
            Tab::Tmux if self.last_tmux.elapsed() >= Duration::from_secs(1) => {
                self.last_tmux = Instant::now();
                self.sessions = tools::tmux_sessions();
                self.tmux_sel = self.tmux_sel.min(self.sessions.len().saturating_sub(1));
                self.tmux_text = match self.sessions.get(self.tmux_sel) {
                    Some(s) => tools::tmux_capture(&s.name, 500),
                    None => String::new(),
                };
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
            Tab::System => {
                self.sys.tick();
            }
            _ => {}
        }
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

    pub(crate) fn write_values(&mut self, what: &str) -> Result<(), String> {
        let num = |s: &str| s.trim().parse::<f64>().map_err(|_| format!("not a number: {s}"));
        let path = self.selected.clone().ok_or("no SHM selected")?;
        let fr = self.frame.as_ref().ok_or("no frame")?;
        let (d, es) = (fr.dtype, fr.dtype.size());
        let n = fr.raw.len() / es;
        match what {
            "edit" => {
                let x = num(&self.w_value)?;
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
                let x = num(&self.w_value)?;
                let mut raw = Vec::with_capacity(fr.raw.len());
                for _ in 0..n {
                    tools::encode(d, x, &mut raw);
                }
                self.ask(format!("set every element of {} to {x}?", base(&path)), Action::Write { path, raw, n, what: format!("set to {x}") });
            }
            "random" => {
                let parts: Vec<&str> = self.w_random.split_whitespace().collect();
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
                let file = PathBuf::from(expand(&self.w_npy));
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

    fn create_shm(&mut self) -> Result<(), String> {
        let v = self.w_create.clone();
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
    pub fn tabs_panel(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            for (t, name) in TABS {
                if ui.selectable_label(self.tab == t, name).clicked() {
                    self.tab = t;
                    self.last_info = Instant::now() - Duration::from_secs(10);
                }
            }
        });
        ui.separator();
        // the message or the confirmation, at the bottom
        egui::Panel::bottom("message").show(ui, |ui| match self.confirm.as_ref().map(|(m, _)| m.clone()) {
            Some(m) => {
                ui.horizontal(|ui| {
                    ui.label(RichText::new(m).color(ui.visuals().warn_fg_color));
                    if primary(ui, "yes", true).clicked() {
                        if let Some((_, a)) = self.confirm.take() {
                            self.run_action(a);
                        }
                    }
                    if small(ui, "cancel").clicked() {
                        self.confirm = None;
                        self.say("cancelled");
                    }
                });
            }
            None => {
                ui.label(RichText::new(self.message.clone()).small().weak());
            }
        });
        egui::ScrollArea::vertical().auto_shrink([false, false]).show(ui, |ui| match self.tab {
            Tab::Meta => self.meta_tab(ui),
            Tab::Sems => self.sems_tab(ui),
            Tab::Record => self.record_tab(ui),
            Tab::Latency => self.latency_tab(ui),
            Tab::Snaps => self.snaps_tab(ui),
            Tab::Tmux => self.tmux_tab(ui),
            Tab::Daq => self.daq_tab(ui),
            Tab::System => self.system_tab(ui),
            Tab::Write => self.write_tab(ui),
            Tab::Help => {
                ui.label(RichText::new(HELP).small().monospace());
            }
        });
    }

    fn meta_tab(&mut self, ui: &mut Ui) {
        if self.selected.is_none() {
            ui.weak("select a shared memory");
            return;
        }
        egui::Grid::new("meta").num_columns(2).spacing([24.0, 2.0]).show(ui, |ui| {
            for (k, v) in &self.info {
                ui.label(RichText::new(k).weak());
                ui.label(v);
                ui.end_row();
            }
        });
    }

    /// Every semaphore, as daoShmViewer: a box each, in two columns, the ones a reader
    /// holds in green with its PID and program.
    fn sems_tab(&mut self, ui: &mut Ui) {
        if self.selected.is_none() {
            ui.weak("select a shared memory");
            return;
        }
        let Some(users) = &self.sems else {
            ui.weak("the semaphores' readers are not visible on this system");
            return;
        };
        let n = self.nsem.max(users.iter().map(|(s, _)| s + 1).max().unwrap_or(0));
        let used = users.len();
        ui.label(RichText::new(format!("{n} semaphores: {used} in use, {} free", n.saturating_sub(used))).small().strong());
        let (muted, fg, border) = (ui.visuals().weak_text_color(), ui.visuals().text_color(), ui.visuals().widgets.noninteractive.bg_stroke.color);
        let cell = |ui: &mut Ui, i: usize| {
            let who = users.iter().find(|(s, _)| *s == i).map(|(_, p)| p);
            let text = match who {
                None => "free".to_string(),
                Some(p) if p.is_empty() => "in use · process not visible".to_string(),
                Some(p) => {
                    let list = p.iter().map(|(pid, cmd)| format!("PID {pid} · {}", short_command(cmd))).collect::<Vec<_>>();
                    format!("in use · {}", list.join(", "))
                }
            };
            let used = who.is_some();
            let (rect, _) = ui.allocate_exact_size(egui::vec2(ui.available_width(), 20.0), Sense::hover());
            let p = ui.painter_at(rect);
            if used {
                p.rect_filled(rect, 3.0, plot::GREEN.gamma_multiply(0.25));
            }
            p.rect_stroke(rect, 3.0, Stroke::new(1.0, if used { plot::GREEN } else { border }), StrokeKind::Inside);
            let color = if used { fg } else { muted };
            p.text(rect.left_center() + egui::vec2(8.0, 0.0), egui::Align2::LEFT_CENTER, i.to_string(), egui::FontId::proportional(11.0), color);
            p.text(rect.left_center() + egui::vec2(32.0, 0.0), egui::Align2::LEFT_CENTER, text, egui::FontId::proportional(11.0), color);
        };
        let half = n.div_ceil(2);
        ui.columns(2, |cols| {
            for i in 0..half {
                cell(&mut cols[0], i);
            }
            for i in half..n {
                cell(&mut cols[1], i);
            }
        });
    }

    fn record_tab(&mut self, ui: &mut Ui) {
        let (busy, done, status) = match &self.rec {
            None => (false, false, "nothing recorded yet".to_string()),
            Some(r) => {
                let g = r.lock().unwrap();
                let st = match &g.state {
                    RecState::Recording => format!("recording {}: {}/{} frames", base(&g.path), g.done, g.n),
                    RecState::Done => {
                        format!("{}: {} frames in {:.2} s, {} missed (gaps in cnt0)", base(&g.path), g.cnt0.len(), g.secs, g.gaps)
                    }
                    RecState::Failed(e) => format!("failed: {e}"),
                };
                (g.state == RecState::Recording, g.state == RecState::Done, st)
            }
        };
        ui.weak("N consecutive frames of the selected SHM, each with its cnt0, cnt2 and timestamp");
        ui.horizontal(|ui| {
            field(ui, &mut self.rec_n, "frames", 100.0);
            if primary(ui, "record", !busy).clicked() {
                let n = self.rec_n.trim().parse::<usize>().ok().filter(|n| *n > 0);
                match (n, self.selected.clone()) {
                    (Some(n), Some(p)) => {
                        self.rec = Some(tools::record_start(p, n, 5.0));
                        self.rec_file.clear();
                    }
                    (None, _) => self.say("frames: a number > 0"),
                    (_, None) => self.say("select an SHM"),
                }
            }
            if ui.add_enabled(busy, egui::Button::new(RichText::new("cancel").small())).clicked() {
                if let Some(r) = &self.rec {
                    r.lock().unwrap().cancel = true;
                }
            }
        });
        ui.label(status);
        ui.horizontal(|ui| {
            field(ui, &mut self.rec_file, "file (.npy: frames; .npz: + cnt0, cnt2, timestamps)", 520.0);
            if ui.add_enabled(done, egui::Button::new(RichText::new("save").small())).clicked() {
                let file = PathBuf::from(expand(&self.rec_file));
                let res = match &self.rec {
                    Some(r) => tools::record_save(&r.lock().unwrap(), &file),
                    None => Err("nothing recorded".into()),
                };
                match res {
                    Ok(()) => self.say(format!("saved {}", file.display())),
                    Err(e) => self.say(e),
                }
            }
        });
        if busy {
            ui.ctx().request_repaint_after(Duration::from_millis(100));
        }
    }

    /// As daoShmViewer's SHM Latency tab: the two SHMs, the window, start / stop, the
    /// tmux session, AVG / RMS / n, the values as dots (AVG solid, ±RMS dashed) and their
    /// histogram.
    fn latency_tab(&mut self, ui: &mut Ui) {
        let muted = ui.visuals().weak_text_color();
        let border = ui.visuals().widgets.noninteractive.bg_stroke.color;
        let path = |p: &Option<PathBuf>| p.as_ref().map(|p| p.display().to_string()).unwrap_or_else(|| "-".into());
        for which in [1u8, 2] {
            ui.horizontal(|ui| {
                label(ui, if which == 1 { "SHM 1 (start)" } else { "SHM 2 (end)" }, 110.0, muted);
                let p = if which == 1 { path(&self.lat_a) } else { path(&self.lat_b) };
                ui.add(egui::Label::new(RichText::new(p).small().monospace()).truncate());
                if small(ui, "Set from selection").clicked() {
                    if which == 1 {
                        self.lat_a = self.selected.clone();
                    } else {
                        self.lat_b = self.selected.clone();
                    }
                }
            });
        }
        ui.horizontal(|ui| {
            label(ui, "window (-n)", 110.0, muted);
            field(ui, &mut self.lat_n, "", 80.0);
            if primary(ui, "Start", true).clicked() && self.need_write() {
                let n = self.lat_n.trim().parse::<u32>().ok().filter(|n| *n >= 2);
                match (self.lat_a.clone(), self.lat_b.clone(), n) {
                    (Some(a), Some(b), Some(n)) => match tools::latency_start(&self.reg.dirs[0], &a, &b, n) {
                        Ok(s) => {
                            self.say(format!("started {s}"));
                            self.lat_sel = 0;
                        }
                        Err(e) => self.say(e),
                    },
                    (_, _, None) => self.say("window: a number >= 2"),
                    _ => self.say("set SHM 1 and SHM 2: select them in the list, then Set from selection"),
                }
                self.last_lat = Instant::now() - Duration::from_secs(10);
            }
            if small(ui, "Stop").clicked() && self.need_write() {
                if let Some(n) = self.lat_sessions.get(self.lat_sel).cloned() {
                    self.ask(format!("stop {n}?"), Action::LatencyStop(n));
                }
            }
            if small(ui, "show the array").clicked() {
                if let Some(p) = self.lat_data.as_ref().map(|d| d.array.clone()) {
                    self.reg.scan();
                    self.select(Some(p));
                }
            }
            // several measurements running: pick the one shown
            if self.lat_sessions.len() > 1 {
                for (i, s) in self.lat_sessions.clone().iter().enumerate() {
                    if ui.selectable_label(i == self.lat_sel, s.trim_start_matches(tools::LAT_PREFIX)).clicked() {
                        self.lat_sel = i;
                        self.last_lat = Instant::now() - Duration::from_secs(10);
                    }
                }
            }
        });
        let session = self.lat_sessions.get(self.lat_sel).cloned();
        ui.label(RichText::new(match &session {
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
        })
        .small()
        .color(muted));
        let Some(d) = &self.lat_data else {
            ui.weak("start a measurement: SHM 1, SHM 2, then Start (\"write\" ticked)");
            return;
        };
        let n = d.values.len();
        let st = stats(&d.values);
        let (avg, rms) = (d.avg, d.rms);
        ui.label(RichText::new(format!("AVG: {:9.3} us   RMS: {:9.3} us   n: {}/{}", avg, rms, n, d.pop)).small().monospace());
        // the dots' range: the values and AVG ± RMS, 5 % margins
        let (mut lo, mut hi) = (st.min.min(avg - rms), st.max.max(avg + rms));
        if !(hi > lo) {
            (lo, hi) = (lo - 1.0, hi + 1.0);
        }
        let pad = (hi - lo) * 0.05;
        let yr = (lo - pad, hi + pad);
        let xr = (0.0, (n.max(2) - 1) as f64);
        let blue = Color32::from_rgb(0x4a, 0x9e, 0xff);
        let green = Color32::from_rgb(0x55, 0xdd, 0x55);
        let (rect, _) = ui.allocate_exact_size(egui::vec2(ui.available_width(), 150.0), Sense::hover());
        let half = rect.width() / 2.0;
        let left = egui::Rect::from_min_size(rect.min, egui::vec2(half - 8.0, rect.height()));
        let right = egui::Rect::from_min_size(rect.min + egui::vec2(half + 8.0, 0.0), egui::vec2(half - 8.0, rect.height()));
        let p = ui.painter_at(rect);
        plot::axes(&p, left, xr, yr, "", "latency (µs)", border, muted, |p, b| {
            let at = |i: usize, v: f64| {
                egui::pos2(
                    b.left() + b.width() * ((i as f64 - xr.0) / (xr.1 - xr.0)) as f32,
                    b.top() + b.height() * (1.0 - ((v - yr.0) / (yr.1 - yr.0)) as f32),
                )
            };
            let hline = |v: f64, dashed: bool| {
                let y = at(0, v).y;
                if dashed {
                    p.extend(egui::Shape::dashed_line(&[egui::pos2(b.left(), y), egui::pos2(b.right(), y)], Stroke::new(1.0, green), 4.0, 2.0));
                } else {
                    p.line_segment([egui::pos2(b.left(), y), egui::pos2(b.right(), y)], Stroke::new(1.0, green));
                }
            };
            hline(avg, false);
            hline(avg + rms, true);
            hline(avg - rms, true);
            let stride = (d.values.len() / 5000).max(1);
            for (i, v) in d.values.iter().enumerate().step_by(stride) {
                if v.is_finite() {
                    p.circle_filled(at(i, *v), 2.0, blue);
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
        plot::axes(&p, right, (hlo, hhi), (0.0, cmax * 1.05), "latency (µs)", "count", border, muted, |p, b| {
            let w = b.width() / nbins as f32;
            for (k, c) in counts.iter().enumerate() {
                let h = b.height() * (*c as f64 / (cmax * 1.05)) as f32;
                let r = egui::Rect::from_min_size(egui::pos2(b.left() + w * k as f32, b.bottom() - h), egui::vec2(w, h));
                p.rect_filled(r, 0.0, blue.gamma_multiply(0.5));
                p.rect_stroke(r, 0.0, Stroke::new(1.0, blue), StrokeKind::Inside);
            }
        });
    }

    fn snaps_tab(&mut self, ui: &mut Ui) {
        ui.weak(format!("daoSnapshot.py files in {}", self.snapdir.display()));
        ui.horizontal(|ui| {
            field(ui, &mut self.snap_name, "name (empty: a time stamp)", 300.0);
            if primary(ui, "create", true).clicked() && self.need_write() {
                let t = self.snap_name.trim().to_string();
                let name = if t.is_empty() { format!("snapshot_{}", stamp()) } else { t };
                if !tools::valid_name(&name) {
                    self.say("snapshot name: letters, digits, _ - . only");
                } else {
                    self.snap_busy = Some(format!("daoSnapshot.py create {name}…"));
                    tools::snapshot_run("create", self.snapdir.clone(), name, self.snap_result.clone());
                }
            }
            if small(ui, "load selected").clicked() && self.need_write() {
                if let Some(n) = self.snaps.get(self.snap_sel).map(|s| s.name.clone()) {
                    self.ask(
                        format!("load {n}? it recreates every SHM saved in it (overwriting the current ones) and restarts the tmux sessions' commands"),
                        Action::SnapLoad(n),
                    );
                }
            }
            if let Some(b) = &self.snap_busy {
                ui.weak(b);
            }
        });
        egui::Grid::new("snaps").num_columns(3).spacing([24.0, 0.0]).show(ui, |ui| {
            for (i, s) in self.snaps.iter().enumerate() {
                if ui.selectable_label(i == self.snap_sel, &s.name).clicked() {
                    self.snap_sel = i;
                }
                ui.weak(format!("{:.1} MB", s.bytes as f64 / 1e6));
                ui.weak(fmt_time(s.mtime));
                ui.end_row();
            }
        });
    }

    fn tmux_tab(&mut self, ui: &mut Ui) {
        let sel = self.sessions.get(self.tmux_sel).map(|s| s.name.clone());
        ui.horizontal_top(|ui| {
            ui.vertical(|ui| {
                ui.set_width(260.0);
                for (i, s) in self.sessions.iter().enumerate() {
                    let text = format!("{}{}", s.name, if s.attached { " (attached)" } else { "" });
                    if ui.selectable_label(i == self.tmux_sel, text).clicked() {
                        self.tmux_sel = i;
                        self.last_tmux = Instant::now() - Duration::from_secs(10);
                    }
                }
            });
            ui.vertical(|ui| {
                if let Some(name) = sel {
                    ui.horizontal(|ui| {
                        ui.weak(format!("tmux attach -t {name}"));
                        if small(ui, "open in a terminal").clicked() {
                            let r = std::process::Command::new("x-terminal-emulator").args(["-e", "tmux", "attach", "-t", &name]).spawn();
                            if let Err(e) = r {
                                self.say(format!("x-terminal-emulator: {e} (run: tmux attach -t {name})"));
                            }
                        }
                    });
                }
                let text: Vec<&str> = self.tmux_text.lines().rev().take(200).collect::<Vec<_>>().into_iter().rev().collect();
                ui.label(RichText::new(text.join("\n")).small().monospace());
            });
        });
    }

    fn daq_tab(&mut self, ui: &mut Ui) {
        let muted = ui.visuals().weak_text_color();
        let (state, err) = self.daq_state.lock().unwrap().clone();
        ui.label(format!(
            "DAQ server: {}{}",
            state.clone().unwrap_or_else(|| "?".into()),
            if err.is_empty() { String::new() } else { format!("  ({err})") }
        ));
        ui.horizontal(|ui| {
            if small(ui, "add selected SHM").clicked() {
                if let Some(p) = self.selected.clone() {
                    let s = DaqSource::smem(&p);
                    if !self.daq.sources.iter().any(|x| x.uri == s.uri) {
                        self.daq.sources.push(s);
                        self.daq_sel = self.daq.sources.len() - 1;
                    }
                }
            }
            field(ui, &mut self.daq_file, "file source (absolute path)", 260.0);
            if small(ui, "add file").clicked() {
                let f = self.daq_file.trim().to_string();
                if !f.starts_with('/') {
                    self.say("an absolute path");
                } else {
                    let s = DaqSource::file(&f);
                    if !self.daq.sources.iter().any(|x| x.uri == s.uri) {
                        self.daq.sources.push(s);
                    }
                }
            }
            if small(ui, "remove").clicked() && self.daq_sel < self.daq.sources.len() {
                self.daq.sources.remove(self.daq_sel);
                self.daq_sel = self.daq_sel.min(self.daq.sources.len().saturating_sub(1));
            }
            field(ui, &mut self.daq_root, "root storage", 220.0);
            if small(ui, "set root").clicked() {
                self.daq.root = self.daq_root.trim().to_string();
                let m = format!("root storage {}", self.daq.root);
                self.say(m);
            }
        });
        ui.horizontal_top(|ui| {
            ui.vertical(|ui| {
                ui.set_width(420.0);
                for (i, s) in self.daq.sources.iter().enumerate() {
                    if ui.selectable_label(i == self.daq_sel, RichText::new(&s.uri).small()).clicked() {
                        self.daq_sel = i;
                        self.daq_field = 0;
                    }
                }
            });
            let smem = self.daq.sources.get(self.daq_sel).map(|s| s.is_smem()).unwrap_or(false);
            if smem {
                ui.vertical(|ui| {
                    for (i, key) in tools::SMEM_KEYS.iter().enumerate() {
                        let val = self.daq.sources[self.daq_sel].get(key).unwrap_or("").to_string();
                        let boolean = *key == "metadata_only" || *key == "eager_start";
                        let shown = if val.is_empty() { "(unset)".to_string() } else { val.clone() };
                        let r = ui.horizontal(|ui| {
                            label(ui, key, 120.0, muted);
                            ui.selectable_label(i == self.daq_field, shown)
                        });
                        if r.inner.clicked() {
                            self.daq_field = i;
                            let s = &mut self.daq.sources[self.daq_sel];
                            if boolean {
                                let cur = s.get(key).map(|x| x == "true").unwrap_or(*key == "eager_start");
                                s.set(key, Some((!cur).to_string()));
                            } else {
                                self.daq_value = val;
                            }
                        }
                    }
                    ui.horizontal(|ui| {
                        field(ui, &mut self.daq_value, "value (empty: unset)", 200.0);
                        if small(ui, "set field").clicked() {
                            let key = tools::SMEM_KEYS[self.daq_field];
                            let val = self.daq_value.trim().to_string();
                            let r = match self.daq.sources.get_mut(self.daq_sel) {
                                None => Err("no source".to_string()),
                                Some(s) if val.is_empty() => {
                                    s.set(key, None);
                                    Ok(())
                                }
                                Some(_) if key != "format" && val.parse::<i64>().is_err() => Err(format!("{key}: a whole number (empty: unset)")),
                                Some(s) => {
                                    s.set(key, Some(val));
                                    Ok(())
                                }
                            };
                            if let Err(e) = r {
                                self.say(e);
                            }
                        }
                    });
                });
            }
        });
        ui.horizontal(|ui| {
            field(ui, &mut self.daq_io, "configuration file (YAML)", 360.0);
            if small(ui, "export").clicked() {
                let f = PathBuf::from(expand(&self.daq_io));
                match std::fs::write(&f, self.daq.to_yaml()) {
                    Ok(()) => self.say(format!("exported {}", f.display())),
                    Err(e) => self.say(format!("{}: {e}", f.display())),
                }
            }
            if small(ui, "import").clicked() {
                let f = PathBuf::from(expand(&self.daq_io));
                match std::fs::read_to_string(&f).map_err(|e| e.to_string()).and_then(|t| DaqConfig::from_yaml(&t)) {
                    Ok(c) => {
                        self.daq = c;
                        self.daq_sel = 0;
                        let m = format!("imported {}: {} sources", f.display(), self.daq.sources.len());
                        self.say(m);
                    }
                    Err(e) => self.say(format!("{}: {e}", f.display())),
                }
            }
            if primary(ui, "start / finish", true).clicked() && self.need_write() {
                if state.as_deref() == Some("Acquiring") {
                    self.ask("finish the DAQ session?".into(), Action::DaqFinish);
                } else if self.daq.sources.is_empty() {
                    self.say("no source: add the selected SHM or a file");
                } else {
                    let m = format!("start a DAQ session with {} sources?", self.daq.sources.len());
                    self.ask(m, Action::DaqStart);
                }
            }
            if small(ui, "recover").clicked() && self.need_write() {
                self.ask("recover the DAQ server?".into(), Action::DaqRecover);
            }
        });
    }

    /// The System tab: a summary, the cores as load bars, the threads (pinned real-time ones
    /// preempted in red, sharing their core in amber) and the GPUs (libdaoSysInfo, read once a
    /// second while shown).
    fn system_tab(&mut self, ui: &mut Ui) {
        let muted = ui.visuals().weak_text_color();
        ui.horizontal(|ui| {
            ui.label(RichText::new(self.sys.reading.summary.clone()).small().strong());
            if self.sys.unavailable() {
                return;
            }
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                ui.add_space(14.0); // clear of the scroll bar
                if small(ui, "save").on_hover_text("the last reading as JSON in $DAODATA (or here): every thread with its note").clicked() {
                    let m = match self.sys.save() {
                        Ok(path) => format!("saved {path}"),
                        Err(e) => format!("not saved: {e}"),
                    };
                    self.say(m);
                }
                if ui.checkbox(&mut self.sys.kernel, RichText::new("kernel").small()).on_hover_text("the kernel's threads too").changed() {
                    self.sys.refresh();
                }
                if small(ui, format!("threads: {}", self.sys.which.name())).on_hover_text("pinned: allowed on half the cores or fewer").clicked() {
                    self.sys.which = self.sys.which.next();
                    self.sys.refresh();
                }
            });
        });
        if self.sys.unavailable() {
            return;
        }
        cores_bars(ui, &self.sys.reading.cores);
        ui.add_space(4.0);

        // the GPUs, one line each
        for g in &self.sys.reading.gpus {
            let num = |v: f32| if v < 0.0 { "?".to_string() } else { format!("{v:.0}") };
            let power = if g.power < 0 { "?".to_string() } else { format!("{:.0} W", g.power as f32 / 1000.0) };
            let temp = if g.temperature < 0 { "?".to_string() } else { format!("{} °C", g.temperature) };
            ui.horizontal(|ui| {
                ui.label(RichText::new(format!("GPU {} {}", g.index, g.name())).small().strong());
                ui.label(RichText::new(format!("{}%", num(g.util))).small().color(load_color(g.util)));
                ui.label(
                    RichText::new(format!(
                        "mem {} / {} MiB · {} · SM {} MHz · {} · {}",
                        g.mem_used >> 20,
                        g.mem_total >> 20,
                        temp,
                        num(g.sm_clock as f32),
                        power,
                        g.throttle_text()
                    ))
                    .small()
                    .color(muted),
                );
            });
        }
        ui.add_space(4.0);

        // the threads, busiest first
        let notes = &self.sys.reading.notes;
        let red = Color32::from_rgb(229, 83, 75);
        let amber = Color32::from_rgb(212, 167, 44);
        egui::Grid::new("sys-threads").striped(true).spacing([14.0, 1.0]).show(ui, |ui| {
            for h in ["PID", "TID", "process", "thread", "core", "may run on", "policy", "prio", "load %", "invol/s", "note"] {
                ui.label(RichText::new(h).small().strong().color(muted));
            }
            ui.end_row();
            for t in self.sys.reading.threads.iter().take(400) {
                let (color, note) = match notes.get(&t.tid) {
                    Some((Level::Error, n)) => (Some(red), n.as_str()),
                    Some((Level::Warning, n)) => (Some(amber), n.as_str()),
                    None => (None, ""),
                };
                let cell = |ui: &mut Ui, text: String| {
                    let r = RichText::new(text).small().monospace();
                    ui.label(match color {
                        Some(c) => r.color(c),
                        None => r,
                    });
                };
                cell(ui, t.pid.to_string());
                cell(ui, t.tid.to_string());
                cell(ui, t.process());
                cell(ui, t.name());
                cell(ui, t.cpu.to_string());
                cell(ui, if t.isolated != 0 { format!("{} (isolated)", t.affinity()) } else { t.affinity() });
                cell(ui, t.policy_name().to_string());
                cell(ui, t.prio().to_string());
                cell(ui, format!("{:.1}", t.load));
                cell(ui, format!("{:.1}", t.nivcsw_rate));
                cell(ui, note.to_string());
                ui.end_row();
            }
        });
    }

    fn write_tab(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            self.write_box(ui, "allow writes");
            ui.weak(if self.write {
                "(as --write; untick: read-only again)"
            } else {
                "to set, randomise, edit or load the SHMs and create new ones (as --write)"
            });
        });
        if !self.write {
            return;
        }
        let muted = ui.visuals().weak_text_color();
        let cursor = match (self.cursor, self.cursor_value()) {
            (Some((r, c)), Some(v)) => format!("picked pixel [{r}, {c}] = {}", fmt_value(v)),
            _ => "no pixel picked: click one in the image or the table (or double-click a table cell to edit it)".into(),
        };
        ui.weak(format!(
            "the selected SHM ({}), through libdao: cnt0, timestamp and semaphores as any writer",
            self.selected.as_ref().map(|p| base(p)).unwrap_or_else(|| "none".into())
        ));
        let mut act = None;
        ui.horizontal(|ui| {
            label(ui, "value", 70.0, muted);
            field(ui, &mut self.w_value, "value", 160.0);
            if small(ui, "edit picked pixel").clicked() {
                act = Some("edit");
            }
            if small(ui, "set every element").clicked() {
                act = Some("set");
            }
            ui.weak(cursor);
        });
        ui.horizontal(|ui| {
            label(ui, "random", 70.0, muted);
            field(ui, &mut self.w_random, "min max", 160.0);
            if small(ui, "fill with random values").clicked() {
                act = Some("random");
            }
        });
        ui.horizontal(|ui| {
            label(ui, ".npy", 70.0, muted);
            field(ui, &mut self.w_npy, ".npy file", 360.0);
            if small(ui, "load into the SHM").clicked() {
                act = Some("npy");
            }
        });
        let mut create = false;
        ui.horizontal(|ui| {
            label(ui, "create", 70.0, muted);
            field(ui, &mut self.w_create, "name shape [type], e.g. myShm 128,128 float32", 360.0);
            if small(ui, format!("create in {}", self.reg.dirs[0].display())).clicked() {
                create = true;
            }
        });
        if let Some(what) = act {
            if let Err(e) = self.write_values(what) {
                self.say(e);
            }
        }
        if create {
            if let Err(e) = self.create_shm() {
                self.say(e);
            }
        }
    }
}

/// The colour of a load: green, amber above 60 %, red above 90 %.
fn load_color(load: f32) -> Color32 {
    if load > 90.0 {
        Color32::from_rgb(229, 83, 75)
    } else if load > 60.0 {
        Color32::from_rgb(212, 167, 44)
    } else {
        Color32::from_rgb(63, 174, 99)
    }
}

/// The cores as load bars, "12 i [=====     ] 45%", in as many columns of COLUMN points as fit.
/// An isolated core has an "i" and its number in the accent colour, a nohz_full one an "n".
fn cores_bars(ui: &mut Ui, cores: &[sysinfo::Core]) {
    const COLUMN: f32 = 200.0;
    const LINE: f32 = 15.0;
    if cores.is_empty() {
        return;
    }
    let cols = ((ui.available_width() / COLUMN).floor() as usize).clamp(1, cores.len());
    let rows = cores.len().div_ceil(cols);
    let (rect, _) = ui.allocate_exact_size(egui::vec2(ui.available_width(), rows as f32 * LINE), Sense::hover());
    let p = ui.painter_at(rect);
    let fg = ui.visuals().text_color();
    let muted = ui.visuals().weak_text_color();
    let accent = ui.visuals().selection.bg_fill;
    let trough = ui.visuals().extreme_bg_color;
    let font = egui::FontId::monospace(10.0);
    let colw = rect.width() / cols as f32;
    for (i, c) in cores.iter().enumerate() {
        let x = rect.left() + (i / rows) as f32 * colw;
        let y = rect.top() + (i % rows) as f32 * LINE;
        let mark = if c.isolated != 0 { "i" } else if c.nohz != 0 { "n" } else { "" };
        p.text(egui::pos2(x, y + LINE / 2.0), egui::Align2::LEFT_CENTER, format!("{:>3} {}", c.id, mark), font.clone(), if c.isolated != 0 { accent } else { fg });
        let bar = egui::Rect::from_min_size(egui::pos2(x + 40.0, y + 3.0), egui::vec2((colw - 90.0).max(10.0), LINE - 6.0));
        p.rect_filled(bar, 2.0, trough);
        if c.online != 0 {
            let w = bar.width() * c.load.clamp(0.0, 100.0) / 100.0;
            p.rect_filled(egui::Rect::from_min_size(bar.min, egui::vec2(w, bar.height())), 2.0, load_color(c.load));
            p.text(egui::pos2(bar.right() + 40.0, y + LINE / 2.0), egui::Align2::RIGHT_CENTER, format!("{:.0}%", c.load), font.clone(), fg);
        } else {
            p.text(egui::pos2(bar.right() + 40.0, y + LINE / 2.0), egui::Align2::RIGHT_CENTER, "off", font.clone(), muted);
        }
    }
}
