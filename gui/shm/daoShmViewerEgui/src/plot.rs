//! The plots, drawn with egui's painter: line, bars, histogram, trend, and a plot with
//! axes (the latency tab). As daoShmViewerGpui's.

use std::collections::VecDeque;

use eframe::egui::{self, Align2, Color32, FontId, Painter, Pos2, Rect, Stroke, StrokeKind};

use crate::view::{fmt_value, stats, HistPoint};

pub const BLUE: Color32 = Color32::from_rgb(0x3b, 0x82, 0xf6);
pub const GREEN: Color32 = Color32::from_rgb(0x22, 0xc5, 0x5e);
pub const RED: Color32 = Color32::from_rgb(0xef, 0x44, 0x44);
pub const AMBER: Color32 = Color32::from_rgb(0xf5, 0x9e, 0x0b);
const MAX_POINTS: usize = 1000; // line and bars: at most this many segments drawn

pub fn frame(p: &Painter, r: Rect, border: Color32) {
    p.rect_stroke(r, 0.0, Stroke::new(1.0, border), StrokeKind::Inside);
}

pub fn y_of(v: f64, range: (f64, f64), r: Rect) -> f32 {
    let (lo, hi) = range;
    let t = if v.is_finite() { ((v - lo) / (hi - lo)).clamp(0.0, 1.0) } else { 0.0 };
    r.bottom() - r.height() * t as f32
}

/// A polyline through screen points.
pub fn polyline(p: &Painter, pts: Vec<Pos2>, color: Color32) {
    if pts.len() >= 2 {
        p.line(pts, Stroke::new(1.5, color));
    }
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

/// A vector as a line, scaled to the range.
pub fn line(p: &Painter, r: Rect, data: &[f64], range: (f64, f64), color: Color32) {
    if data.len() < 2 {
        return;
    }
    let mut pts = Vec::new();
    for (t, lo, hi) in segments(data) {
        if !lo.is_finite() {
            continue;
        }
        // the segment's min and max, so that its peaks show
        for v in if lo == hi { vec![lo] } else { vec![lo, hi] } {
            pts.push(Pos2::new(r.left() + r.width() * t, y_of(v, range, r)));
        }
    }
    polyline(p, pts, color);
}

/// A vector as bars from 0 (or the range's edge when it does not contain 0); long vectors
/// as at most MAX_POINTS bars, each spanning its segment's values and 0.
pub fn bars(p: &Painter, r: Rect, data: &[f64], range: (f64, f64), color: Color32) {
    let segs = segments(data);
    let n = segs.len().max(1);
    let base = 0.0f64.clamp(range.0, range.1);
    let w = r.width() / n as f32;
    for (i, (_, lo, hi)) in segs.iter().enumerate() {
        if !lo.is_finite() {
            continue;
        }
        let top = y_of(hi.max(base), range, r);
        let bottom = y_of(lo.min(base), range, r);
        let x = r.left() + w * i as f32;
        let b = Rect::from_min_size(Pos2::new(x, top), egui::vec2((w * 0.85).max(1.0), (bottom - top).max(1.0)));
        p.rect_filled(b, 0.0, color);
    }
}

/// The histogram of the values in the range (64 bins).
pub fn histogram(p: &Painter, r: Rect, data: &[f64], range: (f64, f64), color: Color32) {
    const BINS: usize = 64;
    let mut counts = vec![0usize; BINS];
    let (lo, hi) = range;
    for &v in data.iter().filter(|v| v.is_finite()) {
        let t = ((v - lo) / (hi - lo)).clamp(0.0, 0.999_999);
        counts[(t * BINS as f64) as usize] += 1;
    }
    let max = *counts.iter().max().unwrap_or(&1).max(&1) as f32;
    let w = r.width() / BINS as f32;
    for (i, c) in counts.iter().enumerate() {
        let h = r.height() * (*c as f32 / max);
        let b = Rect::from_min_size(Pos2::new(r.left() + w * i as f32, r.bottom() - h), egui::vec2(w * 0.9, h));
        p.rect_filled(b, 0.0, color);
    }
}

/// The trend: a (and b, c for min / mean / max) over the last points, its range written.
pub fn trend(p: &Painter, r: Rect, hist: &VecDeque<HistPoint>, text: Color32) {
    let a: Vec<f64> = hist.iter().map(|h| h.a).collect();
    let b: Vec<f64> = hist.iter().map(|h| h.b).collect();
    let c: Vec<f64> = hist.iter().map(|h| h.c).collect();
    let all: Vec<f64> = a.iter().chain(&b).chain(&c).copied().filter(|v| v.is_finite()).collect();
    let st = stats(&all);
    let range = if st.n == 0 || st.max <= st.min { (st.min - 0.5, st.max + 0.5) } else { (st.min, st.max) };
    line(p, r, &a, range, BLUE);
    if b.iter().any(|v| v.is_finite()) {
        line(p, r, &b, range, GREEN);
        line(p, r, &c, range, RED);
    }
    if st.n > 0 {
        p.text(
            r.left_top() + egui::vec2(6.0, 3.0),
            Align2::LEFT_TOP,
            format!("{} .. {}", fmt_value(range.0), fmt_value(range.1)),
            FontId::proportional(11.0),
            text,
        );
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

/// A plot with axes in `outer`: ticks and their values on the left and below, an axis
/// title for each; `paint` draws in the plot area (its rectangle given).
pub fn axes(
    p: &Painter,
    outer: Rect,
    xr: (f64, f64),
    yr: (f64, f64),
    xlabel: &str,
    ylabel: &str,
    border: Color32,
    muted: Color32,
    paint: impl FnOnce(&Painter, Rect),
) {
    const LEFT: f32 = 44.0;
    const BOTTOM: f32 = 30.0;
    const TOP: f32 = 16.0; // the y axis title, above the plot
    let r = Rect::from_min_max(Pos2::new(outer.left() + LEFT, outer.top() + TOP), Pos2::new(outer.right() - 4.0, outer.bottom() - BOTTOM));
    let font = FontId::proportional(11.0);
    let fx = |v: f64| r.left() + r.width() * ((v - xr.0) / (xr.1 - xr.0)) as f32;
    let fy = |v: f64| r.bottom() - r.height() * ((v - yr.0) / (yr.1 - yr.0)) as f32;
    for t in ticks(yr.0, yr.1, 4) {
        let y = fy(t);
        p.line_segment([Pos2::new(r.left(), y), Pos2::new(r.right(), y)], Stroke::new(1.0, border.gamma_multiply(0.4)));
        p.text(Pos2::new(r.left() - 4.0, y), Align2::RIGHT_CENTER, tick_label(t), font.clone(), muted);
    }
    for t in ticks(xr.0, xr.1, 6) {
        p.text(Pos2::new(fx(t), r.bottom() + 2.0), Align2::CENTER_TOP, tick_label(t), font.clone(), muted);
    }
    if !ylabel.is_empty() {
        p.text(outer.left_top(), Align2::LEFT_TOP, ylabel, font.clone(), muted);
    }
    if !xlabel.is_empty() {
        p.text(Pos2::new(r.center().x, outer.bottom()), Align2::CENTER_BOTTOM, xlabel, font, muted);
    }
    frame(p, r, border);
    paint(&p.with_clip_rect(r), r);
}
