"""Backend selection. Platform backends are imported lazily so their native deps stay optional."""

from __future__ import annotations

import sys

from .base import Backend
from .fake import FakeBackend

__all__ = ["Backend", "FakeBackend", "default_backend", "load_backend"]


def load_backend(name: str, **options) -> Backend:
    """Create a backend by name: 'windows', 'macos', 'linux' or 'fake'."""
    if name == "windows":
        from .windows import WindowsBackend
        return WindowsBackend(**options)
    if name == "macos":
        from .macos import MacOSBackend
        return MacOSBackend(**options)
    if name == "linux":
        from .linux import LinuxBackend
        return LinuxBackend(**options)
    if name == "fake":
        return FakeBackend(**options)
    raise ValueError(f"unknown backend {name!r}")


def default_backend(**options) -> Backend:
    """The native backend for this machine."""
    if sys.platform == "win32":
        return load_backend("windows", **options)
    if sys.platform == "darwin":
        return load_backend("macos", **options)
    if sys.platform.startswith("linux"):
        return load_backend("linux", **options)
    raise RuntimeError(f"no native backend for {sys.platform}; pass backend=FakeBackend() or another backend")
