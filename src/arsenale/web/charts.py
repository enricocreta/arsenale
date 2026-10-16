"""Small server-drawn SVG charts. Colours come from CSS variables so light and dark mode both work.

Every mark carries data-tip; static/tips.js shows it on hover and focus.
"""
from __future__ import annotations

from html import escape

from markupsafe import Markup


def _bar_path(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    """Bar with rounded top (data end), square at the baseline."""
    if h <= 0:
        return ""
    r = min(r, w / 2, h)
    return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + w - r:.1f} "
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")


def nice_max(v: float) -> float:
    if v <= 0:
        return 1
    import math
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


def eur_short(v: float | None) -> str:
    if v is None:
        return "–"
    a = abs(v)
    if a >= 1e9:
        return f"€{v / 1e9:.1f}bn"
    if a >= 1e6:
        return f"€{v / 1e6:.1f}m"
    if a >= 1e3:
        return f"€{v / 1e3:.0f}k"
    return f"€{v:.0f}"


def count_fmt(v: float) -> str:
    return f"{v:.0f}" if v == int(v) else f"{v:.1f}"


def bars(points: list[tuple[str, float, str]], height: int = 180, label: str = "", fmt=eur_short) -> Markup:
    """Vertical bars, one series. points = (x label, value, tooltip)."""
    n = len(points)
    if not n:
        return Markup("")
    W, H, left, bottom, top = 1000, height, 64, 26, 10
    pw, ph = W - left - 8, H - bottom - top
    vmax = nice_max(max(v for _, v, _ in points))
    step = pw / n
    bw = max(4.0, min(28.0, step - 2))
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{escape(label)}">']
    for i in range(5):
        y = top + ph - ph * i / 4
        out.append(f'<line class="grid" x1="{left}" x2="{W - 8}" y1="{y:.1f}" y2="{y:.1f}"/>')
        out.append(f'<text class="axis" x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{escape(fmt(vmax * i / 4))}</text>')
    for i, (lab, v, tip) in enumerate(points):
        x = left + i * step + (step - bw) / 2
        h = ph * v / vmax
        out.append(f'<rect class="hit" x="{left + i * step:.1f}" y="{top}" width="{step:.1f}" height="{ph}" '
                   f'data-tip="{escape(tip)}" tabindex="0"/>')
        if h > 0:
            out.append(f'<path class="bar" d="{_bar_path(x, top + ph - h, bw, h)}"/>')
        if n <= 16 or i % max(1, n // 8) == 0:
            out.append(f'<text class="axis" x="{x + bw / 2:.1f}" y="{H - 8}" text-anchor="middle">{escape(lab)}</text>')
    out.append(f'<line class="base" x1="{left}" x2="{W - 8}" y1="{top + ph}" y2="{top + ph}"/></svg>')
    return Markup("".join(out))


def output_line(values: list[float], height: int = 200, label: str = "") -> Markup:
    """Monthly output share (0-100%), with the 100% line and month markers."""
    if not values:
        return Markup("")
    W, H, left, bottom, top = 1000, height, 48, 26, 12
    pw, ph = W - left - 12, H - bottom - top
    n = len(values)
    xs = [left + pw * i / max(1, n - 1) for i in range(n)]
    y = lambda v: top + ph * (1 - max(0.0, min(1.0, v)))  # noqa: E731
    out = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="{escape(label)}">']
    for p in (0, 0.25, 0.5, 0.75, 1):
        out.append(f'<line class="grid" x1="{left}" x2="{W - 12}" y1="{y(p):.1f}" y2="{y(p):.1f}"/>')
        out.append(f'<text class="axis" x="{left - 6}" y="{y(p) + 4:.1f}" text-anchor="end">{p * 100:.0f}%</text>')
    pts = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in zip(xs, values))
    out.append(f'<polygon class="area" points="{left},{y(1):.1f} {pts} {xs[-1]:.1f},{y(1):.1f}"/>')
    out.append(f'<polyline class="line" points="{pts}"/>')
    for i, (x, v) in enumerate(zip(xs, values)):
        out.append(f'<circle class="dot{" dot-low" if v < 0.999 else ""}" cx="{x:.1f}" cy="{y(v):.1f}" r="4"/>')
        out.append(f'<rect class="hit" x="{x - pw / n / 2:.1f}" y="{top}" width="{pw / n:.1f}" height="{ph}" '
                   f'data-tip="Month {i + 1}: output {v * 100:.0f}%" tabindex="0"/>')
        out.append(f'<text class="axis" x="{x:.1f}" y="{H - 8}" text-anchor="middle">m{i + 1}</text>')
    out.append("</svg>")
    return Markup("".join(out))


def spark(values: list[float]) -> Markup:
    """12 tiny bars for a table row: height = output share; impaired months filled."""
    W, H = 72, 20
    bw = W / len(values)
    out = [f'<svg class="spark" viewBox="0 0 {W} {H}" width="{W}" height="{H}" aria-hidden="true">']
    for i, v in enumerate(values):
        h = max(1.5, (H - 2) * v)
        cls = "sp-low" if v < 0.999 else "sp-ok"
        out.append(f'<rect class="{cls}" x="{i * bw + 0.5:.1f}" y="{H - h:.1f}" width="{bw - 1.5:.1f}" height="{h:.1f}" rx="1"/>')
    out.append("</svg>")
    return Markup("".join(out))


def meter(now: float | None, later: float | None, status: str, floor: bool) -> Markup:
    """Saturation now (bar) and in 12 months (tick), on a 0-125% scale with the 100% line."""
    if now is None:
        return Markup('<span class="muted small nowrap">needs revenue</span>')
    scale = 1.25
    w = lambda v: max(0.0, min(1.0, v / scale)) * 100  # noqa: E731
    tip = f"Committed demand is {now * 100:.0f}% of capacity now"
    if later is not None:
        tip += f", {later * 100:.0f}% in 12 months"
    if floor:
        tip += ". Public contracts only: real demand is higher."
    tick = f'<i class="m12" style="left:{w(later):.1f}%"></i>' if later is not None else ""
    return Markup(f'<span class="sat sat-{status}" data-tip="{escape(tip)}" tabindex="0">'
                  f'<span class="sat-track"><b style="width:{w(now):.1f}%"></b>{tick}'
                  f'<i class="m100" style="left:{w(1):.1f}%"></i></span>'
                  f'<span class="sat-num">{"≥ " if floor else ""}{now * 100:.0f}%</span></span>')
