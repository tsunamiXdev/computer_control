"""Real-machine smoke test for the Windows backend. Takes over the mouse and keyboard for about a minute.

    python examples\\win_smoke_test.py            # all steps, writes smoke_report_windows.md
    python examples\\win_smoke_test.py --no-agent # skip the DeepSeek agent step

Press Ctrl+Shift+P at any time to stop. It opens Notepad with a new, unsaved tab and leaves it
open at the end (close it without saving).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import platform
import subprocess
import time
import traceback
from pathlib import Path

from computer_control import Controller, Mode

RESULTS: list[tuple[str, str, str]] = []  # (step, PASS/FAIL/WARN, detail)
TEXT_ROLES = ("document", "text_field", "text_area")


class Warn(Exception):
    """A capability the platform or app does not offer; reported, not counted as a failure."""


def step(name):
    def wrap(fn):
        def run(*args, **kwargs):
            try:
                detail = fn(*args, **kwargs) or ""
                RESULTS.append((name, "PASS", str(detail)))
                print(f"PASS {name}: {detail}")
            except Warn as exc:
                RESULTS.append((name, "WARN", str(exc)))
                print(f"WARN {name}: {exc}")
            except Exception as exc:
                RESULTS.append((name, "FAIL", f"{type(exc).__name__}: {exc}"))
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
                traceback.print_exc()
        return run
    return wrap


@step("environment")
def check_environment():
    admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    try:
        import uiautomation  # noqa: F401
        uia = "uiautomation installed"
    except ImportError as exc:
        raise RuntimeError("pip install -e .[windows,deepseek]") from exc
    return f"Windows {platform.version()}, admin={admin}, {uia}"


@step("kill switch listening")
def check_kill_switch(cc: Controller):
    if not cc.kill_switch or not cc.kill_switch.listening:
        raise RuntimeError("Ctrl+Shift+P listener did not start (another app may own the hotkey)")
    return "Ctrl+Shift+P armed"


@step("screen and screenshot")
def check_screen(cc: Controller):
    w, h = cc.screen_size()
    shot = cc.screenshot()
    return f"screen {w:.0f}x{h:.0f}, screenshot {shot.size[0]}x{shot.size[1]} px, scale {shot.scale:.2f}"


@step("real cursor moves (pixel action)")
def check_cursor(cc: Controller):
    w, h = cc.screen_size()
    errors = []
    for fx, fy in ((0.5, 0.5), (0.25, 0.3), (0.75, 0.7)):
        target = (w * fx, h * fy)
        cc.backend.mouse_move(*target)
        time.sleep(0.15)
        x, y = cc.cursor_position()
        errors.append(max(abs(x - target[0]), abs(y - target[1])))
    if max(errors) > 2:
        raise RuntimeError(f"cursor off by up to {max(errors):.1f} px (DPI scaling?)")
    return f"3 moves, max error {max(errors):.1f} px"


@step("window list")
def check_windows(cc: Controller):
    windows = cc.list_windows()
    focused = [w for w in windows if w.focused]
    return f"{len(windows)} windows; focused: {focused[0].app_name + ' - ' + focused[0].title if focused else 'none'}"


def notepad_window(cc: Controller):
    for w in cc.list_windows():
        if w.app_name.lower() == "notepad":
            return w
    return None


def open_notepad(cc: Controller):
    subprocess.Popen(["notepad.exe"])
    deadline = time.time() + 10
    while time.time() < deadline and notepad_window(cc) is None:
        time.sleep(0.3)
    window = notepad_window(cc)
    if window is None:
        raise RuntimeError("Notepad window did not appear")
    cc.focus_window(window.window_id)
    time.sleep(1.0)
    cc.press("n", ["ctrl"])  # new tab (Win11) or new document (older Notepad)
    time.sleep(1.5)


def text_area(cc: Controller):
    obs = cc.observe()
    for role in TEXT_ROLES:
        areas = [e for e in obs.find(role=role) if e.source != "visual"]
        if areas:
            return obs, areas[-1]
    raise RuntimeError("no text area in the focused window's accessibility tree:\n" + obs.describe(max_lines=40))


@step("accessibility tree of Notepad")
def check_tree(cc: Controller):
    open_notepad(cc)
    obs, area = text_area(cc)
    return (f"{len(obs.elements)} elements; text area {area.id} role={area.role}, settable={area.settable}, "
            f"readable={area.value is not None}")


@step("background action: set_value")
def check_background(cc: Controller):
    cc.mode = Mode.BACKGROUND
    try:
        _, area = text_area(cc)
        if not area.settable:
            raise Warn(f"Notepad's {area.role} has no writable UIA ValuePattern, so background typing "
                       "is unavailable here (expected for Win11 Notepad)")
        result = cc.set_value(area.id, "background set_value works")
        time.sleep(0.5)
        _, area = text_area(cc)
        if "background set_value works" not in (area.value or "").lower():
            raise RuntimeError(f"value is {area.value!r}")
        return result.summary()
    finally:
        cc.mode = Mode.HYBRID


@step("pixel action: click, select all, type")
def check_pixel(cc: Controller):
    cc.detection_mode, cc.action_mode = Mode.HYBRID, Mode.PIXEL
    try:
        _, area = text_area(cc)
        cc.click(area.id)
        cc.hotkey("ctrl", "a")
        cc.type_text("pixel typing works")
        time.sleep(0.5)
        _, area = text_area(cc)
        if area.value is None:
            raise Warn("typed, but the text area is not readable through UIA to confirm")
        if "pixel typing works" not in area.value.lower():
            raise RuntimeError(f"value is {area.value!r}")
        return "typed text read back through UI Automation"
    finally:
        cc.mode = Mode.HYBRID


@step("DeepSeek one-shot")
def check_deepseek():
    from computer_control.generation import DeepSeekAdapter
    adapter = DeepSeekAdapter()
    reply = adapter.complete("Reply with the single word OK.", max_tokens=200)
    if not reply.strip():
        raise RuntimeError("empty reply")
    return f"model {adapter.model} replied {reply.strip()[:40]!r}"


@step("DeepSeek agent in Notepad")
def check_agent(cc: Controller):
    from computer_control.agent import Agent
    goal = ("The frontmost window is Notepad. Replace all of the text in the current tab with exactly: "
            "hello from deepseek. Then verify and call done.")
    agent = Agent(cc, max_turns=8, max_seconds=180,
                  on_step=lambda s: print(f"  agent {'ok  ' if s.ok else 'FAIL'} {s.call.name} "
                                          f"{json.dumps(s.call.arguments)}: {s.output[:120]}"))
    result = agent.run(goal)
    _, area = text_area(cc)
    if "hello from deepseek" not in (area.value or "").lower():
        raise RuntimeError(f"agent said {result.summary!r}; text is {area.value!r}")
    return f"{result.turns} turns, {len(result.steps)} actions, tokens {result.usage}"


def write_report() -> None:
    passed = sum(r == "PASS" for _, r, _ in RESULTS)
    warned = sum(r == "WARN" for _, r, _ in RESULTS)
    lines = [f"# Windows smoke test: {passed}/{len(RESULTS)} passed, {warned} warnings", "",
             f"Windows {platform.version()} ({platform.release()}), {platform.machine()}, "
             f"Python {platform.python_version()}", "",
             "| Step | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {r} | {d.replace('|', '/').replace(chr(10), ' ')[:300]} |" for n, r, d in RESULTS]
    Path("smoke_report_windows.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-agent", action="store_true")
    args = parser.parse_args()
    print("Taking over mouse and keyboard. Press Ctrl+Shift+P to stop.")
    check_environment()
    if RESULTS[-1][1] == "FAIL":
        write_report()
        return
    with Controller(mode=Mode.HYBRID, settle_seconds=0.1) as cc:
        check_kill_switch(cc)
        check_screen(cc)
        check_cursor(cc)
        check_windows(cc)
        check_tree(cc)
        check_background(cc)
        check_pixel(cc)
        check_deepseek()
        if not args.no_agent:
            check_agent(cc)
    write_report()


if __name__ == "__main__":
    main()
