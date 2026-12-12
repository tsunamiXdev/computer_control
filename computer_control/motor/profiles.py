"""Saved behavior profiles for the advance-movement motor.

A profile is one consistent set of operating habits: speed (Fitts a/b), path curvature and
handedness, click landing spread, click hold and dwell, typing rhythm, wheel cadence and thinking
time. Every action still varies, drawing its values around the profile's medians (the jitter), but
the habits stay the same across sessions because the profile is saved on disk.

* ``default_profile()`` loads the profile named ``default``, creating and saving one the first
  time. ``motor="advance-movement"`` uses it when no profile is given.
* ``new_profile(name)`` shuffles a new profile from population ranges and saves it as ``name``.
* ``load_profile(name)`` loads a saved profile; ``list_profiles()`` lists them.

Profiles live in a per-user folder, outside any repository:

* macOS: ``~/Library/Application Support/computer_control/profiles``
* Windows: ``%APPDATA%\\computer_control\\profiles``
* Linux: ``$XDG_CONFIG_HOME/computer_control/profiles`` (default ``~/.config/...``)

Set ``COMPUTER_CONTROL_HOME`` to use ``<that folder>/profiles`` instead.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..errors import InvalidArgument
from .profile import MotorProfile

DEFAULT = "default"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class ProfileNotFound(InvalidArgument):
    code = "PROFILE_NOT_FOUND"


def profiles_dir() -> Path:
    """The folder saved profiles live in (not created until a profile is saved)."""
    home = os.environ.get("COMPUTER_CONTROL_HOME")
    if home:
        return Path(home).expanduser() / "profiles"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "computer_control" / "profiles"


def _path(name: str) -> Path:
    if not isinstance(name, str) or not _NAME.match(name) or name.endswith(".json"):
        raise InvalidArgument(f"profile name {name!r}: use 1-64 letters, digits, '_', '-' or '.', "
                              "starting with a letter or digit")
    return profiles_dir() / f"{name}.json"


def save_profile(profile: MotorProfile, name: str, *, overwrite: bool = False) -> Path:
    """Save ``profile`` as ``name``. Refuses to replace an existing profile unless ``overwrite``."""
    path = _path(name)
    if path.exists() and not overwrite:
        raise InvalidArgument(f"profile {name!r} already exists at {path}; pass overwrite=True to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"name": name, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "format": 1, "profile": profile.to_dict()}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash never leaves half a profile
    return path


def load_profile(name: str) -> MotorProfile:
    """Load the saved profile called ``name``. ``"default"`` is created on first use."""
    path = _path(name)
    if not path.exists() and name == DEFAULT:
        try:
            new_profile(DEFAULT)
        except InvalidArgument:  # another process created it first
            pass
    if not path.exists():
        raise ProfileNotFound(f"no profile {name!r} in {path.parent}; saved: {list_profiles() or 'none'}")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return MotorProfile.from_dict(data.get("profile", data))


def new_profile(name: str, *, seed: int | None = None, overwrite: bool = False, **overrides: Any) -> MotorProfile:
    """Shuffle a new profile from population ranges (``MotorProfile.sample``) and save it as
    ``name``. ``overrides`` fix chosen fields, e.g. ``think=True``."""
    profile = MotorProfile.sample(seed, **overrides)
    save_profile(profile, name, overwrite=overwrite)
    return profile


def default_profile() -> MotorProfile:
    """The saved ``default`` profile, created (shuffled and saved) on first use."""
    return load_profile(DEFAULT)


def list_profiles() -> list[str]:
    folder = profiles_dir()
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


def delete_profile(name: str) -> None:
    path = _path(name)
    if not path.exists():
        raise ProfileNotFound(f"no profile {name!r} in {path.parent}")
    path.unlink()


def resolve(profile: "MotorProfile | str | None") -> MotorProfile:
    """A profile object, a saved profile's name, or None for the default profile."""
    if profile is None:
        return default_profile()
    if isinstance(profile, MotorProfile):
        return profile
    return load_profile(profile)
