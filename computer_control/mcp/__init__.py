"""computer_control as an MCP server (stdio), so Claude Code, Claude Desktop or any MCP client can
observe the screen and drive the mouse, keyboard and apps through CCM.

    pip install "computer_control[mcp,macos]"     # or [mcp,windows] / [mcp,linux]
    python -m computer_control.mcp                  # stdio transport

Options (``python -m computer_control.mcp --help``): starting modes, motor and profile, the .env
file for agent mode, ``--no-agent`` and the screenshot size sent to the client. The Ctrl+Shift+P
emergency stop is on for the whole life of the server.

The server itself lives in ``computer_control.mcp.server`` and needs the ``mcp`` extra;
``computer_control.mcp.session.Session`` holds the state and has no MCP dependency.
"""

from .session import Session


def build_server(session: Session, **kw):
    from .server import build_server as build
    return build(session, **kw)


__all__ = ["Session", "build_server"]
