"""Linux backend: X11 in full, Wayland as far as the compositor allows.

X11 session (or ``session="x11"``):
* Pointer and keyboard: XTEST through ``python-xlib`` (real input, real cursor). Characters
  missing from the keyboard layout are typed by briefly remapping a spare keycode.
* Screenshots: ``mss``. Window list and focus: EWMH (``_NET_CLIENT_LIST``, ``_NET_ACTIVE_WINDOW``).

Wayland session (or ``session="wayland"``):
* Pointer and keyboard: virtual devices through ``/dev/uinput`` (needs write access, see
  ``_uinput.py``). The cursor position can't be read, so the last position sent is returned.
* Screenshots: ``grim`` (wlroots: Sway, Hyprland...), ``gnome-screenshot`` or ``spectacle`` (KDE),
  whichever is installed. Without one, screenshots raise ``Unsupported``.
* Window list: AT-SPI top-level windows (Wayland hides other clients' windows). Focusing a window
  isn't allowed by Wayland compositors and raises ``Unsupported``.

Both: accessibility through AT-SPI (``_atspi.py``), optional. Screen units are X root-window
pixels on X11 and the desktop's logical size on Wayland.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from PIL import Image

from ..accessibility import Element
from ..errors import Unsupported
from ..types import Capabilities, JsonValue, MouseButton, Rect, Screenshot, WindowInfo
from .base import Backend

if not sys.platform.startswith("linux"):  # pragma: no cover - import guard
    raise ImportError("the linux backend only runs on Linux")


def detect_session(env: dict[str, str] | None = None) -> str:
    """'x11' or 'wayland' for the current graphical session."""
    env = os.environ if env is None else env
    kind = env.get("XDG_SESSION_TYPE", "").lower()
    if kind in ("x11", "wayland"):
        return kind
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    raise Unsupported("no graphical session: neither DISPLAY nor WAYLAND_DISPLAY is set")


class LinuxBackend(Backend):
    name = "linux"

    def __init__(self, *, session: str = "auto", use_atspi: bool = True,
                 screen_size: tuple[float, float] | None = None, uinput_path: str = "/dev/uinput") -> None:
        self.session = detect_session() if session == "auto" else session
        if self.session not in ("x11", "wayland"):
            raise ValueError(f"session must be 'auto', 'x11' or 'wayland', not {session!r}")
        self._x: Any = None
        self._uinput: Any = None
        self._uinput_path = uinput_path
        self._screen_size = screen_size
        self._mss: Any = None
        self._buttons_down: set[MouseButton] = set()
        if self.session == "x11":
            from ._x11 import X11Driver
            self._x = X11Driver()
        elif os.environ.get("DISPLAY"):
            # XWayland: its root window has the desktop's logical size, which uinput needs.
            try:
                from ._x11 import X11Driver
                self._x = X11Driver()
            except Exception:
                self._x = None
        self._atspi: Any = None
        if use_atspi:
            from . import _atspi
            try:
                self._atspi = _atspi.AtspiTree()
            except Unsupported:
                self._atspi = None

    # ---------------------------------------------------------------- capabilities
    def capabilities(self) -> Capabilities:
        x11 = self.session == "x11"
        input_ok = x11 or os.access(self._uinput_path, os.W_OK)
        return Capabilities(platform="linux", accessibility=self._atspi is not None,
                            window_list=x11 or self._atspi is not None,
                            permissions={"accessibility": self._atspi is not None,
                                         "screen_recording": x11 or _wayland_grabber() is not None,
                                         "input": input_ok})

    # ---------------------------------------------------------------- input routing
    def _input(self) -> Any:
        if self.session == "x11":
            return self._x
        if self._uinput is None:
            from ._uinput import UInputDriver
            self._uinput = UInputDriver(self.screen_size(), self._uinput_path)
        return self._uinput

    def mouse_move(self, x: float, y: float) -> None:
        self._input().mouse_move(x, y)

    def mouse_button(self, button: MouseButton, down: bool, *, click_count: int = 1) -> None:
        self._input().mouse_button(button, down)
        (self._buttons_down.add if down else self._buttons_down.discard)(MouseButton(button))

    def scroll(self, dx: int, dy: int) -> None:
        self._input().scroll(int(dx), int(dy))

    def cursor_position(self) -> tuple[float, float]:
        return self._input().cursor_position()

    def key(self, key: str, down: bool) -> None:
        self._input().key(key, down)

    def type_text(self, text: str) -> None:
        self._input().type_text(text)

    # ---------------------------------------------------------------- screen
    def screen_size(self) -> tuple[float, float]:
        if self._screen_size is not None:
            return self._screen_size
        if self._x is not None:
            return self._x.screen_size()
        shot = self._grab_wayland()
        self._screen_size = (float(shot.width), float(shot.height))
        return self._screen_size

    def screenshot(self, region: Rect | None = None) -> Screenshot:
        if self.session == "x11":
            return self._screenshot_x11(region)
        image = self._grab_wayland()
        width, _ = self.screen_size()
        scale = image.width / width if width else 1.0  # fractional/HiDPI scaling
        if region is not None:
            box = (int(region.x * scale), int(region.y * scale), int((region.x + region.width) * scale),
                   int((region.y + region.height) * scale))
            return Screenshot(image=image.crop(box), origin=(region.x, region.y), scale=scale)
        return Screenshot(image=image, origin=(0.0, 0.0), scale=scale)

    def _screenshot_x11(self, region: Rect | None) -> Screenshot:
        if self._mss is None:
            try:
                import mss
            except ImportError as exc:
                raise Unsupported("pip install 'computer_control[linux]' for screenshots (needs mss)") from exc
            self._mss = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        if region is None:
            mon = self._mss.monitors[0]  # the whole root window, matching pointer coordinates
            area = {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}
        else:
            area = {"left": int(region.x), "top": int(region.y), "width": max(1, int(region.width)),
                    "height": max(1, int(region.height))}
        raw = self._mss.grab(area)
        image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return Screenshot(image=image, origin=(float(area["left"]), float(area["top"])), scale=1.0)

    def _grab_wayland(self) -> Image.Image:
        command = _wayland_grabber()
        if command is None:
            raise Unsupported("no Wayland screenshot tool: install grim (wlroots), gnome-screenshot "
                              "(GNOME) or spectacle (KDE)")
        with tempfile.TemporaryDirectory(prefix="cc-shot-") as folder:
            path = os.path.join(folder, "shot.png")
            subprocess.run(command + [path], check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with Image.open(path) as image:
                return image.convert("RGB")

    # ---------------------------------------------------------------- windows
    def list_windows(self) -> list[WindowInfo]:
        if self.session == "x11":
            return self._x.list_windows()
        if self._atspi is None:
            raise Unsupported("Wayland hides other apps' windows; install AT-SPI (python3-gi, "
                              "gir1.2-atspi-2.0) to list them through accessibility")
        return self._atspi.list_windows()

    def focus_window(self, window_id: str, *, keyboard: bool = True, accessibility: bool = True) -> None:
        if self.session == "x11" and not window_id.startswith("atspi:"):
            self._x.focus_window(window_id)  # EWMH request: no keyboard, pointer or AT-SPI involved
            return
        raise Unsupported("Wayland compositors don't let one app activate another's window; "
                          "click it or use the desktop's own switcher")

    def open_app(self, name: str) -> None:
        if os.path.exists(name):
            command = ["xdg-open", name] if not os.access(name, os.X_OK) or os.path.isdir(name) else [name]
        elif shutil.which(name):
            command = [name]
        elif shutil.which("gtk-launch"):
            command = ["gtk-launch", name]  # a .desktop id such as "org.gnome.TextEditor"
        else:
            raise Unsupported(f"no program or desktop entry called {name!r}")
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)

    # ---------------------------------------------------------------- accessibility
    def _require_atspi(self) -> Any:
        if self._atspi is None:
            raise Unsupported("AT-SPI is unavailable: sudo apt install python3-gi gir1.2-atspi-2.0 and use "
                              "a venv made with --system-site-packages")
        return self._atspi

    def accessibility_tree(self, window_id: str | None = None, *, max_depth: int = 40,
                           max_elements: int = 3000) -> Element:
        atspi = self._require_atspi()
        info = None
        if self.session == "x11" and not (window_id or "").startswith("atspi:"):
            windows = self._x.list_windows()
            info = next((w for w in windows if w.window_id == window_id), None) if window_id else \
                next((w for w in windows if w.focused), None)
            if window_id and info is None:
                raise Unsupported(f"window {window_id} is not on screen")
        frame = atspi.find_frame(window_id if info is None else None, info)
        return atspi.tree(frame, max_depth=max_depth, max_elements=max_elements)

    def perform(self, element: Element, action: str, value: JsonValue = None) -> bool:
        return self._require_atspi().perform(element, action, value)

    def is_alive(self, element: Element) -> bool:
        return True if self._atspi is None else self._atspi.is_alive(element)

    def close(self) -> None:
        for button in list(self._buttons_down):
            try:
                self.mouse_button(button, False)
            except Exception:
                pass
        if self._uinput is not None:
            self._uinput.close()
        if self._mss is not None:
            self._mss.close()
        if self._x is not None:
            self._x.close()


def _wayland_grabber() -> list[str] | None:
    """Command (without the output path) of the first installed Wayland screenshot tool."""
    if shutil.which("grim"):
        return ["grim"]
    if shutil.which("gnome-screenshot"):
        return ["gnome-screenshot", "-f"]
    if shutil.which("spectacle"):
        return ["spectacle", "-b", "-n", "-o"]
    return None
