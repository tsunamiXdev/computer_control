"""Shared setup for the MCP tests: a session on a fake 2000x1000 screen with a small tree."""

from computer_control import Controller, KillSwitch, Rect
from computer_control.accessibility import Element
from computer_control.backends import FakeBackend
from computer_control.mcp import Session


def make_tree():
    return Element(role="window", name="Settings", bounds=Rect(0, 0, 2000, 1000), children=[
        Element(role="button", name="Display", bounds=Rect(100, 100, 80, 20), actions=("press",)),
        Element(role="text_field", name="Search", bounds=Rect(300, 50, 200, 24), settable=True),
    ])


def make_session(**kw):
    backend = FakeBackend(width=2000, height=1000, tree=make_tree())
    switch = KillSwitch()
    cc = Controller(backend, kill_switch=switch, settle_seconds=0)
    return Session(cc, **kw), backend, switch
