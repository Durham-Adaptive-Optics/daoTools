//! The cores, the threads and the GPUs, through libdaoSysInfo (daoTools' daoSysInfo.h),
//! loaded at run time with dlopen as dao.rs loads libdao: without the library the System tab
//! says so and nothing else changes.
//!
//! The structures mirror daoSysInfo.h field for field (#[repr(C)], fixed-size fields); their
//! sizes are checked by the tests. `findings` is the same analysis as daoSysInfoWidgets.py:
//! which pinned real-time threads are preempted, or share their core with a busy thread.
//!
//! ```ignore
//! let mut s = SysInfo::load()?;
//! s.update();                       // the loads are since the previous update
//! for c in s.cores() { ... }
//! for t in s.threads(Which::Pinned, false) { ... }
//! for g in s.gpus() { ... }
//! ```

use std::collections::HashMap;
use std::ffi::{c_void, CStr, CString};

/// One core (daoSysCore). The percentages are of the time between the last two updates.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default)]
pub struct Core {
    pub id: i32,
    /// 0: offline
    pub online: i32,
    /// in isolcpus
    pub isolated: i32,
    /// in nohz_full
    pub nohz: i32,
    /// busy: all but idle and iowait, %
    pub load: f32,
    pub user: f32,
    pub system: f32,
    pub irq: f32,
    pub iowait: f32,
}

/// One thread (daoSysThread). The context switches and migrations are read for the real-time
/// and pinned threads only.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Thread {
    pub pid: i32,
    pub tid: i32,
    process: [u8; 32],
    name: [u8; 32],
    /// the core it last ran on
    pub cpu: i32,
    /// SCHED_OTHER 0, FIFO 1, RR 2, BATCH 3, IDLE 5
    pub policy: i32,
    /// real-time priority (0: not real-time)
    pub priority: i32,
    pub nice: i32,
    /// % of one core between the last two updates
    pub load: f32,
    /// involuntary context switches a second
    pub nivcsw_rate: f32,
    pub nvcsw: u64,
    pub nivcsw: u64,
    /// -1: unknown
    pub migrations: i64,
    /// the cores it may run on
    pub ncpus: i32,
    /// it may run only on isolated cores
    pub isolated: i32,
    affinity: [u8; 64],
    /// a kernel thread
    pub kernel: i32,
}

/// One NVIDIA GPU (daoSysGpu). -1: unknown.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Gpu {
    pub index: i32,
    name: [u8; 64],
    pub util: f32,
    pub mem_util: f32,
    pub mem_used: u64,
    pub mem_total: u64,
    pub temperature: i32,
    pub sm_clock: i32,
    pub mem_clock: i32,
    /// mW
    pub power: i32,
    /// NVML clock event reasons
    pub throttle: u64,
}

/// A NUL-terminated byte array as text.
fn text(bytes: &[u8]) -> String {
    let end = bytes.iter().position(|b| *b == 0).unwrap_or(bytes.len());
    String::from_utf8_lossy(&bytes[..end]).into_owned()
}

impl Thread {
    /// The process's command name.
    pub fn process(&self) -> String {
        text(&self.process)
    }
    /// The thread's name.
    pub fn name(&self) -> String {
        text(&self.name)
    }
    /// The cores it may run on, as a CPU list ("18-19").
    pub fn affinity(&self) -> String {
        text(&self.affinity)
    }
    /// SCHED_FIFO or SCHED_RR.
    pub fn realtime(&self) -> bool {
        self.policy == 1 || self.policy == 2
    }
    /// "FIFO", "OTHER"...
    pub fn policy_name(&self) -> &'static str {
        match self.policy {
            0 => "OTHER",
            1 => "FIFO",
            2 => "RR",
            3 => "BATCH",
            5 => "IDLE",
            6 => "DEADLINE",
            _ => "?",
        }
    }
    /// The real-time priority, or the nice value of the others.
    pub fn prio(&self) -> i32 {
        if self.realtime() {
            self.priority
        } else {
            self.nice
        }
    }
}

/// NVML's clock event (throttle) reasons, bit and name.
pub const THROTTLE_REASONS: [(u64, &str); 9] = [
    (0x1, "idle"),
    (0x2, "application clocks"),
    (0x4, "power cap"),
    (0x8, "hardware slowdown"),
    (0x10, "sync boost"),
    (0x20, "software thermal"),
    (0x40, "hardware thermal"),
    (0x80, "power brake"),
    (0x100, "display clocks"),
];

impl Gpu {
    pub fn name(&self) -> String {
        text(&self.name)
    }
    /// Why the clocks are lowered ("none" when they are not).
    pub fn throttle_text(&self) -> String {
        let names: Vec<&str> = THROTTLE_REASONS.iter().filter(|(bit, _)| self.throttle & bit != 0).map(|(_, n)| *n).collect();
        if names.is_empty() {
            "none".into()
        } else {
            names.join(", ")
        }
    }
}

/// Which threads (DAO_SYS_THREADS_*).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Which {
    /// SCHED_FIFO or SCHED_RR
    Rt = 1,
    /// real-time, or allowed on half the online cores or fewer
    Pinned = 2,
    All = 3,
}

impl Which {
    pub fn name(self) -> &'static str {
        match self {
            Which::Rt => "real-time",
            Which::Pinned => "real-time or pinned",
            Which::All => "all",
        }
    }
    pub fn next(self) -> Which {
        match self {
            Which::Pinned => Which::Rt,
            Which::Rt => Which::All,
            Which::All => Which::Pinned,
        }
    }
}

const KERNEL: i32 = 0x100;

type OpenFn = unsafe extern "C" fn() -> *mut c_void;
type CloseFn = unsafe extern "C" fn(*mut c_void);
type UpdateFn = unsafe extern "C" fn(*mut c_void) -> i32;
type CoresFn = unsafe extern "C" fn(*mut c_void, *mut Core, i32) -> i32;
type ThreadsFn = unsafe extern "C" fn(*mut c_void, *mut Thread, i32, i32) -> i32;
type GpusFn = unsafe extern "C" fn(*mut c_void, *mut Gpu, i32) -> i32;
type GpuStatusFn = unsafe extern "C" fn(*mut c_void) -> *const libc::c_char;

/// A handle on libdaoSysInfo.
pub struct SysInfo {
    handle: *mut c_void,
    close: CloseFn,
    update: UpdateFn,
    cores: CoresFn,
    threads: ThreadsFn,
    gpus: GpusFn,
    gpu_status: GpuStatusFn,
}

impl SysInfo {
    /// Loads libdaoSysInfo.so ($DAO_SYSINFO_LIB, the loader's path, $DAOROOT/lib, lib64)
    /// and opens a handle; Err says why not.
    pub fn load() -> Result<SysInfo, String> {
        let mut tried = Vec::new();
        if let Ok(lib) = std::env::var("DAO_SYSINFO_LIB") {
            tried.push(lib);
        }
        tried.push("libdaoSysInfo.so".to_string());
        if let Ok(root) = std::env::var("DAOROOT") {
            tried.push(format!("{}/lib/libdaoSysInfo.so", root));
            tried.push(format!("{}/lib64/libdaoSysInfo.so", root));
        }
        for lib in &tried {
            let c = CString::new(lib.as_str()).map_err(|e| e.to_string())?;
            // SAFETY: dlopen / dlsym with valid strings; the symbols' types are daoSysInfo.h's
            let h = unsafe { libc::dlopen(c.as_ptr(), libc::RTLD_NOW) };
            if h.is_null() {
                continue;
            }
            let sym = |n: &str| -> Result<*mut c_void, String> {
                let cn = CString::new(n).unwrap();
                let p = unsafe { libc::dlsym(h, cn.as_ptr()) };
                if p.is_null() {
                    Err(format!("{} has no {}", lib, n))
                } else {
                    Ok(p)
                }
            };
            // SAFETY: the pointers are the functions of daoSysInfo.h, with these signatures
            unsafe {
                let open = std::mem::transmute::<*mut c_void, OpenFn>(sym("daoSysInfoOpen")?);
                let s = SysInfo {
                    handle: std::ptr::null_mut(),
                    close: std::mem::transmute::<*mut c_void, CloseFn>(sym("daoSysInfoClose")?),
                    update: std::mem::transmute::<*mut c_void, UpdateFn>(sym("daoSysInfoUpdate")?),
                    cores: std::mem::transmute::<*mut c_void, CoresFn>(sym("daoSysInfoCores")?),
                    threads: std::mem::transmute::<*mut c_void, ThreadsFn>(sym("daoSysInfoThreads")?),
                    gpus: std::mem::transmute::<*mut c_void, GpusFn>(sym("daoSysInfoGpus")?),
                    gpu_status: std::mem::transmute::<*mut c_void, GpuStatusFn>(sym("daoSysInfoGpuStatus")?),
                };
                let handle = open();
                if handle.is_null() {
                    return Err("daoSysInfoOpen failed".into());
                }
                return Ok(SysInfo { handle, ..s });
            }
        }
        Err("libdaoSysInfo.so not found (daoTools' waf build / install): no System tab".into())
    }

    /// Takes a reading; the loads are over the time since the previous one.
    pub fn update(&mut self) -> Result<(), String> {
        // SAFETY: handle is the open one
        if unsafe { (self.update)(self.handle) } != 0 {
            return Err("daoSysInfoUpdate: /proc cannot be read".into());
        }
        Ok(())
    }

    pub fn cores(&self) -> Vec<Core> {
        // SAFETY: the getters write at most max entries and return how many there are
        get(|p, n| unsafe { (self.cores)(self.handle, p, n) })
    }

    /// The threads selected by which; kernel: the kernel's threads too.
    pub fn threads(&self, which: Which, kernel: bool) -> Vec<Thread> {
        let flags = which as i32 | if kernel { KERNEL } else { 0 };
        // SAFETY: as cores()
        get(|p, n| unsafe { (self.threads)(self.handle, p, n, flags) })
    }

    pub fn gpus(&self) -> Vec<Gpu> {
        // SAFETY: as cores()
        get(|p, n| unsafe { (self.gpus)(self.handle, p, n) })
    }

    /// Why there are no GPUs ("" when NVML works).
    pub fn gpu_status(&self) -> String {
        // SAFETY: a NUL-terminated string owned by the handle
        let p = unsafe { (self.gpu_status)(self.handle) };
        if p.is_null() {
            return String::new();
        }
        unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned()
    }
}

/// Calls a getter with a buffer, again with a larger one when there were more entries.
fn get<T: Copy>(call: impl Fn(*mut T, i32) -> i32) -> Vec<T> {
    let mut cap = 64usize;
    loop {
        let mut buf: Vec<T> = Vec::with_capacity(cap);
        let total = call(buf.as_mut_ptr(), cap as i32).max(0) as usize;
        if total <= cap {
            // SAFETY: the getter wrote `total` entries
            unsafe { buf.set_len(total) };
            return buf;
        }
        cap = total + 16;
    }
}

impl Drop for SysInfo {
    fn drop(&mut self) {
        // SAFETY: closes the handle opened in load()
        unsafe { (self.close)(self.handle) };
    }
}

/// How serious a finding is.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Level {
    /// a pinned real-time thread preempted
    Error,
    /// a pinned real-time thread sharing its core with a busy thread
    Warning,
}

/// A pinned real-time thread preempted more often than this (a second) is an Error.
pub const PREEMPT_RATE: f32 = 1.0;
/// Another thread above this load (%) on a pinned real-time thread's core is a Warning.
pub const SHARE_LOAD: f32 = 5.0;

/// What to look at, per tid (as daoSysInfoWidgets.findings): only the pinned real-time
/// threads that are not the kernel's are judged. threads: give all of them (kernel too) so that
/// every neighbour is seen; online: the online cores.
pub fn findings(threads: &[Thread], online: usize) -> HashMap<i32, (Level, String)> {
    let mut out = HashMap::new();
    let mut by_core: HashMap<i32, Vec<&Thread>> = HashMap::new();
    for t in threads {
        by_core.entry(t.cpu).or_default().push(t);
    }
    for t in threads {
        if t.kernel != 0 || !t.realtime() || t.ncpus == 0 || 2 * t.ncpus as usize > online {
            continue;
        }
        if t.nivcsw_rate >= PREEMPT_RATE {
            out.insert(t.tid, (Level::Error, format!("preempted {:.0}/s", t.nivcsw_rate)));
            continue;
        }
        let others: Vec<&&Thread> =
            by_core.get(&t.cpu).map(|v| v.iter().filter(|o| o.tid != t.tid && o.load > SHARE_LOAD).collect()).unwrap_or_default();
        if let Some(o) = others.iter().max_by(|a, b| a.load.total_cmp(&b.load)) {
            let more = if others.len() > 1 { format!(" +{}", others.len() - 1) } else { String::new() };
            out.insert(t.tid, (Level::Warning, format!("core {} shared with {} ({:.0}%){}", t.cpu, o.process(), o.load, more)));
        }
    }
    out
}

/// [0, 1, 2, 5] -> "0-2,5".
pub fn cpulist(ids: &[i32]) -> String {
    let mut out = Vec::new();
    let mut i = 0;
    while i < ids.len() {
        let mut j = i;
        while j + 1 < ids.len() && ids[j + 1] == ids[j] + 1 {
            j += 1;
        }
        out.push(if i == j { ids[i].to_string() } else { format!("{}-{}", ids[i], ids[j]) });
        i = j + 1;
    }
    out.join(",")
}

/// The one-line summary of a reading, as daoSysInfoWidgets: "20 cores, 13% busy, ...".
pub fn summary(cores: &[Core], shown: usize, notes: &HashMap<i32, (Level, String)>, gpus: usize, gpu_status: &str) -> String {
    let online: Vec<&Core> = cores.iter().filter(|c| c.online != 0).collect();
    let busy = online.iter().map(|c| c.load).sum::<f32>() / online.len().max(1) as f32;
    let isolated: Vec<i32> = cores.iter().filter(|c| c.isolated != 0).map(|c| c.id).collect();
    let mut s = format!("{} cores, {:.0}% busy", online.len(), busy);
    if isolated.is_empty() {
        s += ", none isolated";
    } else {
        s += &format!(", isolated: {}", cpulist(&isolated));
    }
    s += &format!(" · {} threads shown", shown);
    let errors = notes.values().filter(|(l, _)| *l == Level::Error).count();
    let warnings = notes.len() - errors;
    if errors + warnings > 0 {
        s += &format!(" · {} preempted, {} sharing", errors, warnings);
    }
    if gpus == 0 {
        s += &format!(" · {}", if gpu_status.is_empty() { "no GPU" } else { gpu_status });
    }
    s
}

/// One reading, ready to show: the cores, the threads selected (busiest first), the findings
/// on every thread, the GPUs and the summary line.
#[derive(Default)]
pub struct Reading {
    pub cores: Vec<Core>,
    /// the threads shown (Monitor::which, kernel), busiest first
    pub threads: Vec<Thread>,
    /// every thread, the kernel's too, busiest first: what save() writes
    pub all: Vec<Thread>,
    pub notes: HashMap<i32, (Level, String)>,
    pub gpus: Vec<Gpu>,
    pub gpu_status: String,
    pub summary: String,
}

/// What a viewer's System tab holds: libdaoSysInfo, loaded the first time it is shown, the
/// last reading, and the user's choices. tick() reads once a second (the first two readings
/// 0.3 s apart: the loads need two); refresh() reads now.
pub struct Monitor {
    sys: Option<Result<SysInfo, String>>,
    pub reading: Reading,
    /// which threads are shown
    pub which: Which,
    /// the kernel's threads too
    pub kernel: bool,
    next: std::time::Instant,
}

impl Default for Monitor {
    fn default() -> Self {
        Monitor { sys: None, reading: Reading::default(), which: Which::Pinned, kernel: false, next: std::time::Instant::now() }
    }
}

impl Monitor {
    /// Reads when a reading is due; call it as often as the viewer likes while the tab is
    /// shown. Returns true when it read.
    pub fn tick(&mut self) -> bool {
        if std::time::Instant::now() < self.next {
            return false;
        }
        self.refresh();
        true
    }

    /// Reads now (after a change of which / kernel).
    pub fn refresh(&mut self) {
        let first = self.sys.is_none();
        if first {
            self.sys = Some(SysInfo::load());
        }
        let wait = if first { 300 } else { 1000 };
        self.next = std::time::Instant::now() + std::time::Duration::from_millis(wait);
        let s = match self.sys.as_mut() {
            Some(Ok(s)) => s,
            Some(Err(e)) => {
                self.reading.summary = e.clone();
                self.next = std::time::Instant::now() + std::time::Duration::from_secs(3600);
                return;
            }
            None => return,
        };
        if let Err(e) = s.update() {
            self.reading.summary = e;
            return;
        }
        let cores = s.cores();
        let online = cores.iter().filter(|c| c.online != 0).count();
        // the findings see every thread (a neighbour may be any one), the table the selection
        let mut all = s.threads(Which::All, true);
        all.sort_by(|a, b| b.load.total_cmp(&a.load));
        let notes = findings(&all, online);
        let mut threads = s.threads(self.which, self.kernel);
        threads.sort_by(|a, b| b.load.total_cmp(&a.load));
        let gpus = s.gpus();
        let gpu_status = s.gpu_status();
        let summary = summary(&cores, threads.len(), &notes, gpus.len(), &gpu_status);
        self.reading = Reading { cores, threads, all, notes, gpus, gpu_status, summary };
    }

    /// Saves the last reading as JSON, as daoSysInfo.save (Python) does: host, time, summary,
    /// cores, GPUs and every thread with its finding, one per line. The file is
    /// $DAODATA (or the current directory)/daoSysInfo_<host>_<YYYYmmdd_HHMMSS>.json.
    /// Returns its path.
    pub fn save(&self) -> Result<String, String> {
        let r = &self.reading;
        if r.cores.is_empty() {
            return Err("nothing read yet".into());
        }
        let host = hostname();
        let (stamp, iso, epoch) = now_stamps();
        let folder = std::env::var("DAODATA").ok().filter(|d| !d.is_empty()).unwrap_or_else(|| ".".into());
        let path = format!("{}/daoSysInfo_{}_{}.json", folder, host, stamp);
        let mut out = String::from("{\n");
        out += &format!("  \"host\": {},\n", json_str(&host));
        out += &format!("  \"time\": {},\n", json_str(&iso));
        out += &format!("  \"epoch\": {:.3},\n", epoch);
        out += &format!("  \"shown\": {},\n", json_str(match self.which {
            Which::Rt => "rt",
            Which::Pinned => "pinned",
            Which::All => "all",
        }));
        out += &format!("  \"summary\": {},\n", json_str(&summary(&r.cores, r.all.len(), &r.notes, r.gpus.len(), &r.gpu_status)));
        out += &format!("  \"gpuStatus\": {},\n", json_str(&r.gpu_status));
        let cores: Vec<String> = r
            .cores
            .iter()
            .map(|c| {
                format!(
                    "    {{\"id\": {}, \"online\": {}, \"isolated\": {}, \"nohz\": {}, \"load\": {:.2}, \"user\": {:.2}, \"system\": {:.2}, \"irq\": {:.2}, \"iowait\": {:.2}}}",
                    c.id, c.online, c.isolated, c.nohz, c.load, c.user, c.system, c.irq, c.iowait
                )
            })
            .collect();
        out += &format!("  \"cores\": [\n{}\n  ],\n", cores.join(",\n"));
        let gpus: Vec<String> = r
            .gpus
            .iter()
            .map(|g| {
                format!(
                    "    {{\"index\": {}, \"name\": {}, \"util\": {:.2}, \"memUtil\": {:.2}, \"memUsed\": {}, \"memTotal\": {}, \"temperature\": {}, \"smClock\": {}, \"memClock\": {}, \"power\": {}, \"throttle\": {}, \"throttleReasons\": {}}}",
                    g.index,
                    json_str(&g.name()),
                    g.util,
                    g.mem_util,
                    g.mem_used,
                    g.mem_total,
                    g.temperature,
                    g.sm_clock,
                    g.mem_clock,
                    g.power,
                    g.throttle,
                    json_str(&g.throttle_text())
                )
            })
            .collect();
        out += &format!("  \"gpus\": [\n{}\n  ],\n", gpus.join(",\n"));
        let threads: Vec<String> = r
            .all
            .iter()
            .map(|t| {
                let (level, note) = match r.notes.get(&t.tid) {
                    Some((Level::Error, n)) => ("error", n.as_str()),
                    Some((Level::Warning, n)) => ("warning", n.as_str()),
                    None => ("", ""),
                };
                format!(
                    "    {{\"pid\": {}, \"tid\": {}, \"process\": {}, \"name\": {}, \"cpu\": {}, \"policy\": {}, \"priority\": {}, \"nice\": {}, \"load\": {:.2}, \"nivcswRate\": {:.2}, \"nvcsw\": {}, \"nivcsw\": {}, \"migrations\": {}, \"ncpus\": {}, \"isolated\": {}, \"affinity\": {}, \"kernel\": {}, \"policyName\": {}, \"level\": {}, \"note\": {}}}",
                    t.pid,
                    t.tid,
                    json_str(&t.process()),
                    json_str(&t.name()),
                    t.cpu,
                    t.policy,
                    t.priority,
                    t.nice,
                    t.load,
                    t.nivcsw_rate,
                    t.nvcsw,
                    t.nivcsw,
                    t.migrations,
                    t.ncpus,
                    t.isolated,
                    json_str(&t.affinity()),
                    t.kernel,
                    json_str(t.policy_name()),
                    json_str(level),
                    json_str(note)
                )
            })
            .collect();
        out += &format!("  \"threads\": [\n{}\n  ]\n}}\n", threads.join(",\n"));
        let tmp = format!("{}.tmp", path);
        std::fs::write(&tmp, out).map_err(|e| format!("{}: {}", path, e))?;
        std::fs::rename(&tmp, &path).map_err(|e| format!("{}: {}", path, e))?;
        Ok(path)
    }

    /// The library could not be loaded (the summary says why).
    pub fn unavailable(&self) -> bool {
        matches!(self.sys, Some(Err(_)))
    }
}

/// A string as a JSON string literal (quotes, backslashes and control characters escaped).
fn json_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// This machine's name (gethostname), "host" when it cannot be read.
fn hostname() -> String {
    let mut buf = [0u8; 256];
    // SAFETY: gethostname writes at most buf.len() bytes
    if unsafe { libc::gethostname(buf.as_mut_ptr() as *mut libc::c_char, buf.len()) } != 0 {
        return "host".into();
    }
    text(&buf)
}

/// The local time now: "YYYYmmdd_HHMMSS" (file names), "YYYY-mm-ddTHH:MM:SS", and seconds
/// since the epoch.
fn now_stamps() -> (String, String, f64) {
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
    let t = now as libc::time_t;
    // SAFETY: localtime_r with valid pointers
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&t, &mut tm) };
    let (y, mo, d, h, mi, s) = (tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec);
    (format!("{y:04}{mo:02}{d:02}_{h:02}{mi:02}{s:02}"), format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}"), now)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The sizes of daoSysInfo.h's structures (x86-64 / aarch64 Linux): a field added or
    /// moved in one place and not the other fails here.
    #[test]
    fn layout() {
        assert_eq!(std::mem::size_of::<Core>(), 36);
        assert_eq!(std::mem::size_of::<Thread>(), 200);
        assert_eq!(std::mem::size_of::<Gpu>(), 120);
    }

    fn thread(tid: i32, cpu: i32, policy: i32, ncpus: i32, load: f32, rate: f32) -> Thread {
        let mut t: Thread = unsafe { std::mem::zeroed() };
        t.tid = tid;
        t.pid = tid;
        t.cpu = cpu;
        t.policy = policy;
        t.ncpus = ncpus;
        t.load = load;
        t.nivcsw_rate = rate;
        t.process[..4].copy_from_slice(b"busy");
        t
    }

    #[test]
    fn findings_judge_pinned_realtime_threads() {
        let threads = [
            thread(1, 3, 1, 1, 50.0, 0.0),  // pinned FIFO, alone: fine
            thread(2, 4, 1, 1, 50.0, 10.0), // pinned FIFO, preempted: error
            thread(3, 5, 1, 1, 50.0, 0.0),  // pinned FIFO ...
            thread(4, 5, 0, 20, 90.0, 0.0), // ... with a busy neighbour: warning
            thread(5, 5, 1, 20, 50.0, 9.0), // FIFO free to move: not judged
        ];
        let f = findings(&threads, 20);
        assert!(!f.contains_key(&1));
        assert_eq!(f[&2].0, Level::Error);
        assert_eq!(f[&3].0, Level::Warning);
        assert!(f[&3].1.contains("busy (90%)"));
        assert!(!f.contains_key(&5));
    }

    #[test]
    fn json_strings() {
        assert_eq!(json_str("a\"b\\c\nd"), "\"a\\\"b\\\\c\\nd\"");
        assert_eq!(json_str("·"), "\"·\"");
    }

    #[test]
    fn cpulists() {
        assert_eq!(cpulist(&[0, 1, 2, 5, 7, 8]), "0-2,5,7-8");
        assert_eq!(cpulist(&[]), "");
    }
}
