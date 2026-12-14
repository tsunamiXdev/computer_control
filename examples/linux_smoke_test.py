"""Real-machine smoke test for the Linux backend. Takes over the mouse and keyboard for about a minute.

    python examples/linux_smoke_test.py               # all steps, writes smoke_report_linux.md
    python examples/linux_smoke_test.py --no-agent    # skip the DeepSeek agent step
    python examples/linux_smoke_test.py --app gedit   # pick the text editor to drive

Press Ctrl+Shift+P at any time to stop. It opens a text editor (the first one found of
gnome-text-editor, gedit, mousepad, pluma, xed, kate, kwrite; otherwise the GTK test window in
tests/fixtures) and leaves it open at the end (close it without saving).

Setup (Debian/Ubuntu):
    sudo apt install python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 xclip   # wl-clipboard on Wayland
    python3 -m venv --system-site-packages .venv && . .venv/bin/activate
    pip install -e ".[linux,deepseek]"
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from computer_control import Controller, Mode
from computer_control.backends.linux import LinuxBackend, detect_session

RESULTS: list[tuple[str, str, str]] = []  # (step, PASS/FAIL/WARN, detail)
TEXT_ROLES = ("text_area", "document", "text_field")
EDITORS = ("gnome-text-editor", "gedit", "mousepad", "pluma", "xed", "kate", "kwrite")
FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "gtk_test_app.py"
FIXTURE_TITLE = "CCM smoke test"


class Warn(Exception):
    """A capability the session or app does not offer; reported, not counted as a failure."""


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
    session = detect_session()
    bits = [f"session={session}", f"desktop={os.environ.get('XDG_CURRENT_DESKTOP', '?')}"]
    from computer_control.backends import _atspi
    bits.append("AT-SPI ok" if _atspi.available() else "AT-SPI missing (apt install python3-gi gir1.2-atspi-2.0)")
    if session == "wayland":
        bits.append("uinput writable" if os.access("/dev/uinput", os.W_OK) else "NO write access to /dev/uinput")
    return ", ".join(bits)


@step("kill switch listening")
def check_kill_switch(cc: Controller):
    if not cc.kill_switch or not cc.kill_switch.listening:
        raise RuntimeError("Ctrl+Shift+P listener did not start (X11: another app owns the hotkey; "
                           "Wayland: no read access to /dev/input)")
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
    if cc.raw_backend.session == "wayland":
        raise Warn("moved 3 times; Wayland can't read the cursor back, so the position isn't verified")
    if max(errors) > 2:
        raise RuntimeError(f"cursor off by up to {max(errors):.1f} px")
    return f"3 moves, max error {max(errors):.1f} px"


@step("window list")
def check_windows(cc: Controller):
    windows = cc.list_windows()
    focused = [w for w in windows if w.focused]
    return f"{len(windows)} windows; focused: {focused[0].app_name + ' - ' + focused[0].title if focused else 'none'}"


def open_editor(cc: Controller, app: str | None):
    """Start the editor and return its window."""
    before = {w.window_id for w in cc.list_windows()}
    editor = app or next((e for e in EDITORS if shutil.which(e)), None)
    if editor:
        subprocess.Popen([editor], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen([sys.executable, str(FIXTURE), FIXTURE_TITLE], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 15
    while time.time() < deadline:
        new = [w for w in cc.list_windows() if w.window_id not in before]
        if new:
            window = new[-1]
            try:
                cc.focus_window(window.window_id)
            except Exception:
                pass  # Wayland: the compositor focuses new windows itself
            time.sleep(1.5)
            return editor or "GTK test window", window
        time.sleep(0.3)
    raise RuntimeError(f"no new window from {editor or FIXTURE.name}")


def text_area(cc: Controller):
    obs = cc.observe()
    for role in TEXT_ROLES:
        areas = [e for e in obs.find(role=role) if e.source != "visual"]
        if areas:
            return obs, areas[-1]
    raise RuntimeError("no text area in the focused window's accessibility tree:\n" + obs.describe(max_lines=40))


@step("accessibility tree of the editor")
def check_tree(cc: Controller, app: str | None):
    name, window = open_editor(cc, app)
    obs, area = text_area(cc)
    return (f"{name}: {len(obs.elements)} elements; text area {area.id} role={area.role}, "
            f"settable={area.settable}, readable={area.value is not None}")


@step("background action: set_value")
def check_background(cc: Controller):
    cc.mode = Mode.BACKGROUND
    try:
        _, area = text_area(cc)
        if not area.settable:
            raise Warn(f"the editor's {area.role} has no editable AT-SPI text, so background typing is unavailable")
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
            raise Warn("typed, but the text area is not readable through AT-SPI to confirm")
        if "pixel typing works" not in area.value.lower():
            raise RuntimeError(f"value is {area.value!r}")
        return "typed text read back through AT-SPI"
    finally:
        cc.mode = Mode.HYBRID


@step("paste through the clipboard")
def check_paste(cc: Controller):
    cc.detection_mode, cc.action_mode = Mode.HYBRID, Mode.PIXEL
    try:
        _, area = text_area(cc)
        cc.click(area.id)
        cc.hotkey("ctrl", "a")
        cc.paste("pasted: ünïcödé ✓")
        time.sleep(0.5)
        _, area = text_area(cc)
        if "pasted: ünïcödé ✓" not in (area.value or ""):
            raise RuntimeError(f"value is {area.value!r}")
        return "clipboard text pasted and read back"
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


@step("DeepSeek agent in the editor")
def check_agent(cc: Controller):
    from computer_control.agent import Agent
    goal = ("The frontmost window is a text editor. Replace all of the text in it with exactly: "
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
    distro = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux") if hasattr(platform, "freedesktop_os_release") else "Linux"
    lines = [f"# Linux smoke test: {passed}/{len(RESULTS)} passed, {warned} warnings", "",
             f"{distro}, kernel {platform.release()}, {platform.machine()}, Python {platform.python_version()}", "",
             "| Step | Result | Detail |", "|---|---|---|"]
    lines += [f"| {n} | {r} | {d.replace('|', '/').replace(chr(10), ' ')[:300]} |" for n, r, d in RESULTS]
    Path("smoke_report_linux.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-agent", action="store_true", help="skip the DeepSeek steps")
    parser.add_argument("--app", help="text editor command to drive (default: first one installed)")
    args = parser.parse_args()
    print("Taking over mouse and keyboard. Press Ctrl+Shift+P to stop.")
    check_environment()
    if RESULTS[-1][1] == "FAIL":
        write_report()
        return
    with Controller(LinuxBackend(), mode=Mode.HYBRID, settle_seconds=0.1) as cc:
        check_kill_switch(cc)
        check_screen(cc)
        check_cursor(cc)
        check_windows(cc)
        check_tree(cc, args.app)
        check_background(cc)
        check_pixel(cc)
        check_paste(cc)
        if not args.no_agent:
            check_deepseek()
            check_agent(cc)
    write_report()


if __name__ == "__main__":
    main()
