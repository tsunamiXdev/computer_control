"""Run the computer_control MCP server on stdio: ``python -m computer_control.mcp [options]``.

stdout carries the MCP protocol, so nothing else may print there; logs and warnings go to stderr.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m computer_control.mcp",
                                description="computer_control (CCM) MCP server, stdio transport")
    p.add_argument("--mode", choices=["background", "pixel", "hybrid"],
                   help="set both layers (default: detection hybrid, action pixel)")
    p.add_argument("--detection", choices=["background", "pixel", "hybrid"], help="detection (perception) mode")
    p.add_argument("--action", choices=["background", "pixel", "hybrid"], help="action (motor) mode")
    p.add_argument("--motor", choices=["direct", "advance-movement"], help="input shaping (default: direct)")
    p.add_argument("--profile", help="saved behavior profile to use (implies --motor advance-movement)")
    p.add_argument("--env-file", type=Path,
                   help="a .env file with DEEPSEEK_API_KEY etc. for run_task (default: nearest .env from the "
                        "working directory)")
    p.add_argument("--no-agent", action="store_true", help="do not offer the run_task (natural-language) tool")
    p.add_argument("--max-image-edge", type=int, default=1568,
                   help="shrink screenshots sent to the client to this many pixels on the long edge (0: full size)")
    p.add_argument("--backend", choices=["native", "fake"], default="native",
                   help="'fake' records input instead of sending it (for trying the server out)")
    return p.parse_args(argv)


def load_env_file(path: Path) -> None:
    """Copy settings from ``path`` into the environment, without replacing ones already set."""
    from ..env import _parse
    if not path.is_file():
        raise SystemExit(f"--env-file {path} does not exist")
    for key, value in _parse(path).items():
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file.expanduser())
    try:
        from .server import build_server
    except ImportError as exc:  # the mcp extra is missing
        raise SystemExit(f"the MCP server needs the 'mcp' package: pip install 'computer_control[mcp]' ({exc})")

    from ..backends import FakeBackend, default_backend
    from ..controller import Controller
    from .session import Session

    backend = FakeBackend() if args.backend == "fake" else default_backend()
    kwargs: dict = {}
    if args.mode:
        kwargs["mode"] = args.mode
    if args.detection:
        kwargs["detection"] = args.detection
    if args.action:
        kwargs["action"] = args.action
    if args.motor:
        kwargs["motor"] = args.motor
    if args.profile:
        kwargs["profile"] = args.profile
    # kill_switch=True: the shared Ctrl+Shift+P listener starts now, for the server's whole life.
    from ..errors import ComputerControlError
    try:
        controller = Controller(backend, kill_switch=True, **kwargs)
    except (ComputerControlError, ValueError) as exc:  # e.g. an unknown --profile
        raise SystemExit(f"computer_control MCP server: {exc}")
    session = Session(controller, max_image_edge=args.max_image_edge or None, allow_agent=not args.no_agent)
    switch = controller.kill_switch
    if switch is not None and not switch.listening and args.backend == "native":
        print("computer_control: warning: the Ctrl+Shift+P emergency stop is not listening "
              "(macOS: grant Accessibility to the app that runs this server; Linux Wayland: "
              "read access to /dev/input)", file=sys.stderr)
    try:
        build_server(session).run("stdio")
    finally:
        session.close()


if __name__ == "__main__":
    main()
