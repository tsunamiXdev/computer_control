"""End-to-end tests of the Linux backend on a real X server (Xvfb in CI).

Opt-in: set CCM_LINUX_DESKTOP=1 with DISPLAY pointing at an X server that runs an EWMH window
manager and the AT-SPI bus, and use a Python that can import gi (python3-gi, gir1.2-gtk-3.0,
gir1.2-atspi-2.0). CI's linux-desktop job sets this up; see .github/workflows/ci.yml.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or os.environ.get("CCM_LINUX_DESKTOP") != "1"
    or not os.environ.get("DISPLAY"),
    reason="needs CCM_LINUX_DESKTOP=1 and an X server")

APP = Path(__file__).parent / "fixtures" / "gtk_test_app.py"
TITLE = "CCM linux desktop test"


@pytest.fixture(scope="module")
def app():
    import gi  # noqa: F401  (opted in, so a missing python3-gi is a failure, not a skip)
    proc = subprocess.Popen([sys.executable, str(APP), TITLE])
    yield proc
    proc.terminate()
    proc.wait(5)


@pytest.fixture(scope="module")
def backend(app):
    from computer_control.backends.linux import LinuxBackend
    b = LinuxBackend()
    deadline = time.time() + 15
    while time.time() < deadline and not any(w.title == TITLE for w in b.list_windows()):
        time.sleep(0.2)
    yield b
    b.close()


@pytest.fixture
def cc(backend):
    from computer_control import Controller, KillSwitch, Mode
    switch = KillSwitch()
    controller = Controller(backend, detection=Mode.HYBRID, action=Mode.PIXEL, kill_switch=switch,
                            settle_seconds=0.2)
    window = next(w for w in backend.list_windows() if w.title == TITLE)
    controller.focus_window(window.window_id)
    time.sleep(0.3)
    return controller


def _find(cc, role, name=None):
    obs = cc.observe()
    found = [e for e in obs.find(role=role, name=name) if e.source == "accessibility"]
    assert found, obs.describe(max_lines=60)
    return found[0]


def test_capabilities_and_screen(backend):
    caps = backend.capabilities()
    assert caps.platform == "linux" and caps.accessibility and caps.window_list
    w, h = backend.screen_size()
    shot = backend.screenshot()
    assert shot.size == (int(w), int(h))
    part = backend.screenshot(__import__("computer_control").Rect(10, 20, 100, 50))
    assert part.size == (100, 50) and part.origin == (10, 20)


def test_pointer_moves_real_cursor(backend):
    for target in ((100, 120), (640, 400), (1000, 700)):
        backend.mouse_move(*target)
        assert backend.cursor_position() == target


def test_window_list_and_focus(cc, backend):
    window = next(w for w in backend.list_windows() if w.title == TITLE)
    assert window.focused and window.pid and window.bounds.width >= 400


def test_accessibility_tree(cc):
    obs = cc.observe()
    roles = {e.role for e in obs.elements.values()}
    assert {"text_field", "button", "checkbox", "text_area"} <= roles, obs.describe()


def test_pixel_click_and_typing(cc):
    from computer_control import Mode
    cc.action_mode = Mode.PIXEL
    before = _find(cc, "text", None)
    cc.click(_find(cc, "button", "Count").id)
    time.sleep(0.3)
    assert any("clicks: 1" in (e.name or "") for e in cc.observe().find(role="text")), before
    entry = _find(cc, "text_field")
    result = cc.type_text("Hello, X11! ü€", entry.id)
    assert result.route in ("keyboard", "pointer", None) or result.ok
    time.sleep(0.3)
    assert _find(cc, "text_field").value == "Hello, X11! ü€"
    cc.hotkey("ctrl", "a")
    cc.press("backspace")
    time.sleep(0.2)
    assert _find(cc, "text_field").value == ""


def test_unmapped_characters_reach_a_busy_app(cc, app):
    """The app reads the key events late, after every character was sent."""
    import signal
    import threading
    entry = _find(cc, "text_field")
    cc.click(entry.id)
    cc.hotkey("ctrl", "a")
    time.sleep(0.2)
    app.send_signal(signal.SIGSTOP)
    resume = threading.Timer(1.0, app.send_signal, [signal.SIGCONT])
    resume.start()
    try:
        cc.backend.type_text("ü€ñü")
    finally:
        resume.join()
    time.sleep(0.5)
    assert _find(cc, "text_field").value == "ü€ñü"


def test_background_actions(cc):
    from computer_control import Mode
    cc.action_mode = Mode.BACKGROUND
    position = cc.cursor_position()
    cc.set_value(_find(cc, "text_field").id, "set through AT-SPI")
    cc.invoke(_find(cc, "checkbox", "Enabled").id, "toggle")
    time.sleep(0.3)
    assert _find(cc, "text_field").value == "set through AT-SPI"
    assert _find(cc, "checkbox", "Enabled").value == "on"
    assert cc.cursor_position() == position  # background mode never touched the pointer


def test_advance_movement_motor(cc):
    from computer_control import Mode
    cc.action_mode = Mode.PIXEL
    cc.set_motor("advance-movement")
    try:
        cc.click(_find(cc, "button", "Count").id)
        assert cc.last_timeline is not None and len(cc.last_timeline.events) > 5
    finally:
        cc.set_motor("direct")


def test_paste_uses_clipboard(cc):
    import shutil
    if not (shutil.which("xclip") or shutil.which("xsel")):
        pytest.skip("no xclip/xsel")
    from computer_control import Mode
    cc.action_mode = Mode.PIXEL
    entry = _find(cc, "text_field")
    cc.click(entry.id)
    cc.hotkey("ctrl", "a")
    cc.paste("pasted on linux")
    time.sleep(0.3)
    assert _find(cc, "text_field").value == "pasted on linux"


def test_mcp_server_over_stdio(app):
    pytest.importorskip("mcp")
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "computer_control.mcp", "--no-agent"],
                                       env=dict(os.environ))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                status = await session.call_tool("get_status", {})
                windows = await session.call_tool("list_windows", {})
                observed = await session.call_tool("observe", {})
                pictured = await session.call_tool("observe", {"screenshot": True})
                return status, windows, observed, pictured

    status, windows, observed, pictured = asyncio.run(run())
    assert not status.is_error and "linux" in str(status.content)
    assert TITLE in str(windows.content)
    assert {c.type for c in observed.content} == {"text"} and "Count" in str(observed.content)  # tree first
    assert "image" in {c.type for c in pictured.content}


# Last: the listener keeps its XGrabKey for the rest of the process.
def test_emergency_stop_hotkey(backend):
    from computer_control import Controller, EmergencyStop, KillSwitch
    switch = KillSwitch()
    assert switch.start(), "XGrabKey for Ctrl+Shift+P failed"
    cc = Controller(backend, kill_switch=switch)
    try:  # injected through XTEST, so the grab sees it like a real press; it may stop the hotkey itself
        cc.hotkey("ctrl", "shift", "p")
    except EmergencyStop:
        pass
    assert switch.wait(2.0)
    assert not any(cc.held_inputs.values())  # the stop released ctrl and shift
    with pytest.raises(EmergencyStop):
        cc.mouse_move((10, 10), screen=True)
    switch.reset()
