"""Draw the README figures from the real motor code: python docs/motor_figures.py

Plans movements with computer_control.motor (nothing touches the mouse) and writes
docs/img/motor-kinematics.svg and docs/img/motor-aim-timing.svg. Standard library only.
"""

from __future__ import annotations

import math
from pathlib import Path

from computer_control import Rect
from computer_control.motor import MotorProfile, fitts_id, fitts_time
from computer_control.motor.aim import aim_point, target_width
from computer_control.motor.trajectory import reach

OUT = Path(__file__).parent / "img"
INK, MUTED, GRID, BLUE, SURFACE, BUTTON = "#191919", "#666666", "#e6e6e6", "#257de0", "#ffffff", "#eef1f5"


class Svg:
    def __init__(self, w: int, h: int, title: str) -> None:
        self.w, self.h = w, h
        self.body = [f"<title>{title}</title>", f'<rect width="{w}" height="{h}" rx="8" fill="{SURFACE}"/>']

    def text(self, x, y, s, size=12, fill=MUTED, anchor="start", weight=400):
        self.body.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
                         f'text-anchor="{anchor}" font-weight="{weight}">{s}</text>')

    def line(self, x1, y1, x2, y2, stroke=GRID, width=1.0, dash=""):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.body.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                         f'stroke="{stroke}" stroke-width="{width}"{d}/>')

    def path(self, pts):
        d = "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts)
        self.body.append(f'<path d="{d}" fill="none" stroke="{BLUE}" stroke-width="2" '
                         'stroke-linejoin="round" stroke-linecap="round"/>')

    def dot(self, x, y, r=2.0, opacity=1.0):
        self.body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{BLUE}" fill-opacity="{opacity}"/>')

    def button(self, x, y, w, h):
        self.body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="4" '
                         f'fill="{BUTTON}" stroke="#c4cad3"/>')

    def save(self, name):
        head = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" role="img" '
                'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif">')
        (OUT / name).write_text("\n".join([head, *self.body, "</svg>"]) + "\n", encoding="utf-8", newline="\n")


def derivative(ts, vs):
    mids = [(a + b) / 2 for a, b in zip(ts, ts[1:])]
    return mids, [(b - a) / (t1 - t0) for a, b, t0, t1 in zip(vs, vs[1:], ts, ts[1:])]


def kinematics_figure() -> None:
    # Tremor is off here because it would hide the shape of the jerk curve.
    p = MotorProfile(seed=8, tremor_px=0.0)
    rng = p.rng()
    start, rect = (0.0, 0.0), Rect(560, 250, 120, 40)
    aim = aim_point(rect, rect.center, p, rng)
    width = target_width(rect, start, aim, p)
    samples = [(0.0, *start), *reach(start, aim, width, p, rng)]
    dist = math.hypot(*aim)

    s = Svg(960, 470, "One planned pointer movement: path, position, velocity, acceleration and jerk")
    s.text(24, 34, "One planned reach to a 120 × 40 px button", 16, INK, weight=600)
    s.text(24, 54, "Each dot is one 125 Hz pointer sample: close together is slow, far apart is fast")
    k, ox, oy = 0.66, 34, 128
    s.line(ox, oy, ox + aim[0] * k, oy + aim[1] * k, MUTED, 1.5, "6 4")
    s.button(ox + rect.x * k, oy + rect.y * k, rect.width * k, rect.height * k)
    for _, x, y in samples:
        s.dot(ox + x * k, oy + y * k, 2.4)
    s.text(ox - 4, oy - 12, "start")
    s.text(ox + (rect.x + rect.width / 2) * k, oy + (rect.y + rect.height) * k + 18, "target", anchor="middle")
    s.text(24, 432, f"{dist:.0f} px in {samples[-1][0]:.2f} s. The dashed line is the straight path.")
    s.text(24, 450, "Tremor is turned off in this figure so the jerk curve stays readable.")

    ts = [t for t, _, _ in samples]
    ux, uy = aim[0] / dist, aim[1] / dist
    pos = [x * ux + y * uy for _, x, y in samples]
    tv, vel = derivative(ts, pos)
    ta, acc = derivative(tv, vel)
    tj, jerk = derivative(ta, acc)
    left, right, h = 620, 936, 66
    for i, (name, unit, t, v) in enumerate([("Position", "px", ts, pos), ("Velocity", "px/s", tv, vel),
                                            ("Acceleration", "px/s²", ta, acc), ("Jerk", "px/s³", tj, jerk)]):
        top = 44 + i * 100
        lo, hi = min(0.0, min(v)), max(v)

        def y_of(value):
            return top + h - (value - lo) / (hi - lo) * h
        s.text(left, top - 10, f'{name} <tspan fill="{MUTED}" font-weight="400">{unit}</tspan>', 13, INK, weight=600)
        s.text(right, top - 10, f"peak {hi:,.0f}", anchor="end")
        s.line(left, y_of(0), right, y_of(0), "#c4c4c4")
        s.text(left - 8, y_of(0) + 4, "0", anchor="end")
        s.path([(left + a / ts[-1] * (right - left), y_of(b)) for a, b in zip(t, v)])
    s.text(left, 450, "0 s")
    s.text(right, 450, f"{ts[-1]:.2f} s", anchor="end")
    s.save("motor-kinematics.svg")


def aim_timing_figure() -> None:
    p = MotorProfile(seed=5)
    rng = p.rng()
    s = Svg(960, 400, "Click landing points on three button sizes, and movement time against Fitts's law")
    s.text(24, 34, "Where clicks land: 150 planned per button", 16, INK, weight=600)
    s.text(24, 54, "Spread follows the size and shape of the target; the cross is its center")
    for w, h, x, y, k in [(160, 40, 34, 84, 2.2), (60, 60, 34, 216, 2.2), (24, 24, 270, 255, 2.2)]:
        rect = Rect(0, 0, w, h)
        s.button(x, y, w * k, h * k)
        for _ in range(150):
            px, py = aim_point(rect, rect.center, p, rng)
            s.dot(x + px * k, y + py * k, 2.0, 0.55)
        cx, cy = x + w * k / 2, y + h * k / 2
        s.line(cx - 6, cy, cx + 6, cy, INK, 1.5)
        s.line(cx, cy - 6, cx, cy + 6, INK, 1.5)
        s.text(x, y + h * k + 18, f"{w} × {h} px")

    s.text(520, 34, "Movement time grows with difficulty", 16, INK, weight=600)
    s.text(520, 54, "300 planned reaches; the dashed line is the profile's Fitts's law")
    left, right, top, bottom, max_id, max_t = 556, 930, 100, 340, 7.0, 2.0
    X = lambda i: left + i / max_id * (right - left)
    Y = lambda t: bottom - t / max_t * (bottom - top)
    for t in (0, 0.5, 1.0, 1.5, 2.0):
        s.line(left, Y(t), right, Y(t))
        s.text(left - 8, Y(t) + 4, f"{t:.1f}", anchor="end")
    for i in range(0, 8):
        s.text(X(i), bottom + 18, str(i), anchor="middle")
    for _ in range(300):
        d, w = rng.uniform(60, 1200), math.exp(rng.uniform(math.log(12), math.log(200)))
        mt = reach((0, 0), (d, 0), w, p, rng)[-1][0]
        s.dot(X(fitts_id(d, w)), Y(mt), 2.4, 0.55)
    s.line(X(0), Y(fitts_time(0, 1, p.fitts_a, p.fitts_b)), X(7), Y(p.fitts_a + 7 * p.fitts_b), INK, 1.5, "6 4")
    s.text(left - 32, 84, "seconds")
    s.text((left + right) / 2, bottom + 40, "Index of difficulty, log2(distance / width + 1), in bits", anchor="middle")
    s.save("motor-aim-timing.svg")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    kinematics_figure()
    aim_timing_figure()
    print(f"wrote {OUT}")
