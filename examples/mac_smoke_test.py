"""Real-machine smoke test for the macOS backend. Takes over the mouse and keyboard for about a minute.

    python examples/mac_smoke_test.py            # all steps, writes smoke_report.md
    python examples/mac_smoke_test.py --no-agent # skip the DeepSeek agent step

Press Ctrl+Shift+P at any time to stop. It opens TextEdit with a new, unsaved document and
leaves it open at the end (close it without saving).
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import time
import traceback
from pathlib import Path

from computer_control import Controller, Mode
from computer_control.backends.macos import MacOSBackend

RESULTS: list[tuple[str, bool, str]] = []


def step(name):
    def wrap(fn):
        def run(*args, **kwargs):
            try:
                detail = fn(*args, **kwargs) or ""
                RESULTS.append((name, True, str(detail)))
                print(f"PASS {name}: {detail}")
            except Exception as exc:
                RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
                traceback.print_exc()
        return run
    return wrap


@step("permissions")
def check_permissions():
    perms = MacOSBackend.permissions()
    if not all(perms.values()):
        perms = MacOSBackend.request_permissions()
    if not all(perms.values()):
        raise RuntimeError(f"missing: {perms}. Grant them to the app running Python, restart it, run again")
    return perms


@step("kill switch listening")
def check_kill_switch(cc: Controller):
    if not cc.kill_switch or not cc.kill_switch.listening:
        raise RuntimeError("Ctrl+Shift+P listener did not start")
    return "Ctrl+Shift+P armed"


@step("screen and screenshot")
def check_screen(cc: Controller):
    w, h = cc.screen_size()
    shot = cc.screenshot()
    return f"screen {w:.0f}x{h:.0f} points, screenshot {shot.size[0]}x{shot.size[1]} px, scale {shot.scale:.2f}"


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
        raise RuntimeError(f"cursor off by up to {max(errors):.1f} points")
    return f"3 moves, max error {max(errors):.1f} points"


@step("window list")
def check_windows(cc: Controller):
    windows = cc.list_windows()
    focused = [w for w in windows if w.focused]
    return f"{len(windows)} windows; focused: {focused[0].app_name + ' - ' + focused[0].title if focused else 'none'}"


def open_textedit(cc: Controller):
    subprocess.run(["open", "-a", "TextEdit"], check=True)
    time.sleep(2.0)
    cc.press("n", ["cmd"])  # new document (also dismisses the open panel's default)
    time.sleep(1.5)


def text_area(cc: Controller):
    obs = cc.observe()
    areas = obs.find(role="text_area")
    if not areas:
        raise RuntimeError("no text area in the focused window's accessibility tree:\n" + obs.describe(max_lines=40))
    return obs, areas[0]


@step("accessibility tree of TextEdit")
def check_tree(cc: Controller):
    open_textedit(cc)
    obs, area = text_area(cc)
    return f"{len(obs.elements)} elements; text area {area.id}, settable={area.settable}"


@step("background action: set_value")
def check_background(cc: Controller):
    cc.mode = Mode.BACKGROUND
    try:
        _, area = text_area(cc)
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
        cc.hotkey("cmd", "a")
        cc.type_text("pixel typing works")
        time.sleep(0.5)
        _, area = text_area(cc)
        if "pixel typing works" not in (area.value or "").lower():
            raise RuntimeError(f"value is {area.value!r}")
        return "typed text read back through accessibility"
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


@step("DeepSeek agent in TextEdit")
def check_agent(cc: Controller):
    from computer_control.agent import Agent
    goal = ("The frontmost window is a TextEdit document. Replace all of its text with exactly: "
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
    passed = sum(ok for _, ok, _ in RESULTS)
    lines = [f"# macOS smoke test: {passed}/{len(RESULTS)} passed", "",
             f"macOS {platform.mac_ver()[0]}, {platform.machine()}, Python {platform.python_version()}", "",
             "| Step | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {'PASS' if ok else 'FAIL'} | {d.replace('|', '/').replace(chr(10), ' ')[:300]} |"
              for n, ok, d in RESULTS]
    Path("smoke_report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-agent", action="store_true")
    args = parser.parse_args()
    print("Taking over mouse and keyboard. Press Ctrl+Shift+P to stop.")
    check_permissions()
    if not RESULTS[-1][1]:  # nothing else can work without Accessibility and Screen Recording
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
