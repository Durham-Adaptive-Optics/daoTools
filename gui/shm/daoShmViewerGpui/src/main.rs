//! daoShmViewerGpui -- the DAO shared memory viewer, on GPUI (gpui-kit).
//!
//!     daoShmViewerGpui [-d DIR]... [--write] [--snapshot-dir D] [--light] [NAME]
//!
//! The SHMs of the directories (default /tmp) on the left, with a filter; the selected one
//! live on the right: an image (colour map, scale, range; zoom with the wheel, pan by
//! dragging, the value under the mouse) or, for a vector, a plot; below, the tabs of
//! daoShmViewer: metadata, semaphores, quick record, SHM-to-SHM latency, snapshots, tmux
//! sessions, DAQ, and the writes (--write). The SHM reading and the tools are daoShmTui's
//! (gui/shm/daoShmTui/src: shm.rs, cmap.rs, tools.rs, dao.rs), included as they are.

#[allow(dead_code)]
#[path = "../../daoShmTui/src/cmap.rs"]
mod cmap;
#[allow(dead_code)]
#[path = "../../daoShmTui/src/dao.rs"]
mod dao;
#[allow(dead_code)]
#[path = "../../daoShmTui/src/shm.rs"]
mod shm;
#[allow(dead_code)]
#[path = "../../daoShmTui/src/tools.rs"]
mod tools;

mod tools_ui;
mod view;

use std::path::PathBuf;

use gpui_kit::component::{Root, Theme, ThemeMode};
use gpui_kit::*;

pub struct Args {
    pub dirs: Vec<PathBuf>,
    pub write: bool,
    pub snapdir: PathBuf,
    pub select: Option<String>,
    pub light: bool,
    pub fps: f64,
    pub size: (f32, f32),
}

pub fn title(write: bool) -> &'static str {
    if write {
        "DAO Shared Memory Viewer (write)"
    } else {
        "DAO Shared Memory Viewer"
    }
}

const HELP: &str = "daoShmViewerGpui [-d DIR]... [--size WxH] [--fps N] [--write] [--snapshot-dir D] [--light] [NAME]

The DAO shared memories of DIR (default /tmp), live.
  -d, --dir DIR     a directory of *.im.shm files (repeatable; default /tmp)
  --size WxH        the window's size (default 1300x900)
  --fps N           frames per second at most (default 10, as daoShmViewer; the button too)
  --write           allow changes: SHMs (set, random, edit, load .npy, create, through libdao),
                    processes (latency measurements, snapshot loads, DAQ sessions), snapshots;
                    the \"write\" box (toolbar, Write tab) does the same while it runs
  --snapshot-dir D  daoSnapshot.py files (default $DAODATA/daoSnapshots)
  --light           light theme (default dark)
  NAME              select the first SHM whose path contains NAME

Image: wheel to zoom, drag to pan, double-click to fit, click to pick a pixel (edited by
the Write tab). Without --write (or the \"write\" box): read-only, the files are mapped read-only.";

fn args() -> Result<Option<Args>, String> {
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
    let snapdir = PathBuf::from(std::env::var("DAODATA").unwrap_or(home)).join("daoSnapshots");
    let mut a = Args { dirs: Vec::new(), write: false, snapdir, select: None, light: false, fps: 10.0, size: (1300.0, 900.0) };
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "-h" | "--help" => {
                println!("{HELP}");
                return Ok(None);
            }
            "-d" | "--dir" => a.dirs.push(PathBuf::from(it.next().ok_or("-d needs a directory")?)),
            "--write" => a.write = true,
            "--snapshot-dir" => a.snapdir = PathBuf::from(it.next().ok_or("--snapshot-dir needs a directory")?),
            "--light" => a.light = true,
            "--size" => {
                let v = it.next().ok_or("--size needs WxH")?;
                let (w, h) = v.split_once('x').ok_or("--size: WxH, e.g. 1100x750")?;
                a.size = (w.parse().map_err(|_| "--size: WxH")?, h.parse().map_err(|_| "--size: WxH")?);
            }
            "--fps" => {
                a.fps = it.next().and_then(|v| v.parse().ok()).filter(|v: &f64| *v > 0.0).ok_or("--fps needs a number > 0")?
            }
            s if s.starts_with('-') => return Err(format!("unknown option {s} (--help)")),
            _ => a.select = Some(arg),
        }
    }
    if a.dirs.is_empty() {
        a.dirs.push(PathBuf::from("/tmp"));
    }
    Ok(Some(a))
}

fn main() {
    let a = match args() {
        Ok(Some(a)) => a,
        Ok(None) => return,
        Err(e) => {
            eprintln!("daoShmViewerGpui: {e}");
            std::process::exit(2);
        }
    };
    let light = a.light;
    let (ww, wh) = a.size;
    application().with_assets(assets::Assets).run(move |cx| {
        init(cx);
        Theme::change(if light { ThemeMode::Light } else { ThemeMode::Dark }, None, cx);
        let title = title(a.write);
        // the DAO logo in the title bar, as the daoTools GUIs (X11)
        let icon = std::env::var("DAOROOT")
            .ok()
            .and_then(|r| image::open(std::path::Path::new(&r).join("data").join("daoLogo.png")).ok())
            .map(|i| std::sync::Arc::new(i.resize(64, 64, image::imageops::FilterType::Triangle).to_rgba8()));
        let options = WindowOptions {
            icon,
            app_id: Some("daoShmViewerGpui".into()),
            window_bounds: Some(WindowBounds::Windowed(Bounds::centered(None, size(px(ww), px(wh)), cx))),
            titlebar: Some(TitlebarOptions { title: Some(title.into()), ..Default::default() }),
            ..Default::default()
        };
        open_window(options, cx, move |window, cx| {
            let view = cx.new(|cx| view::Viewer::new(a, window, cx));
            cx.new(|cx| Root::new(view, window, cx))
        })
        .detach_and_log_err(cx);
    });
}
