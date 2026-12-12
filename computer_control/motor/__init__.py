"""The motor layer: how intended actions become pointer and keyboard input.

Perception decides *what* to act on; the motor layer decides *how the hand moves*. A ``Motor``
turns an intent into a ``Timeline`` of timed events, ``validate`` checks the events form a
physically and logically valid sequence, and ``play`` performs them on a backend.

    from computer_control import Controller
    from computer_control.motor import MotorProfile

    profile = MotorProfile.sample(seed=7)          # one simulated person for this session
    with Controller(motor=profile) as cc: ...
"""

from .events import Event, Timeline, validate
from .kinematics import Kinematics, kinematics
from .laws import fitts_id, fitts_time, hick_time, min_jerk
from .motors import Aim, DirectMotor, AdvancedMotor, Motor, make_motor
from .player import play
from .profile import MotorProfile

__all__ = ["Aim", "DirectMotor", "Event", "AdvancedMotor", "Kinematics", "Motor", "MotorProfile", "Timeline",
           "fitts_id", "fitts_time", "hick_time", "kinematics", "make_motor", "min_jerk", "play", "validate"]
