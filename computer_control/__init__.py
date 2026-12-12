"""computer_control: adapter-style computer control with swappable backends.

Quick start::

    from computer_control import Controller, Mode

    with Controller() as cc:        # detection hybrid, action pixel; see cc.set_mode(...)
        obs = cc.observe()
        print(obs.describe())
        cc.click("e12")            # element id from the tree
        cc.type_text("hello")
        cc.hotkey("ctrl", "s")

Natural language::

    from computer_control import Agent
    from computer_control.generation import AnthropicAdapter

    Agent(Controller(), AnthropicAdapter()).run("Open Settings and turn on dark mode")
"""

from .accessibility import Element
from .controller import Controller
from .errors import (AllRoutesFailed, ComputerControlError, ElementNotFound, InvalidArgument,
                     ObservationRequired, PermissionMissing, RouteFailed, RouteTimeout,
                     StaleObservation, Unsupported)
from .killswitch import EmergencyStop, KillSwitch, default_kill_switch
from .motor import MotorProfile, default_profile, list_profiles, load_profile, new_profile, save_profile
from .observation import Observation
from .types import ActionResult, Capabilities, Mode, MouseButton, Rect, Screenshot, WindowInfo


def __getattr__(name: str):
    if name in ("Agent", "AgentResult"):
        from . import agent
        return getattr(agent, name)
    raise AttributeError(name)


__all__ = [
    "Agent", "AgentResult", "ActionResult", "AllRoutesFailed", "Capabilities", "ComputerControlError",
    "Controller", "Element", "EmergencyStop", "KillSwitch", "default_kill_switch", "ElementNotFound", "InvalidArgument", "Mode", "MouseButton", "Observation",
    "ObservationRequired", "PermissionMissing", "Rect", "RouteFailed", "RouteTimeout", "Screenshot",
    "StaleObservation", "Unsupported", "WindowInfo",
    "MotorProfile", "default_profile", "list_profiles", "load_profile", "new_profile", "save_profile",
]
__version__ = "0.1.0"
