"""Advanced-movement demo: moves the real pointer between a few points and prints the kinematics.

Press Ctrl+Shift+P to stop at any time. Nothing is clicked.
"""

from computer_control import Controller, Mode
from computer_control.motor import MotorProfile, kinematics

profile = MotorProfile.sample()
print(f"profile seed {profile.seed}: throughput {1 / profile.fitts_b:.2f} bits/s, "
      f"curvature {profile.curvature:.3f}, handedness {profile.handedness:+d}")

with Controller(action=Mode.PIXEL, detection=Mode.HYBRID, motor=profile, settle_seconds=0.3) as cc:
    w, h = cc.screen_size()
    points = [(w * 0.2, h * 0.3), (w * 0.8, h * 0.35), (w * 0.5, h * 0.8), (w * 0.25, h * 0.6)]
    for x, y in points:
        start = cc.cursor_position()
        cc.hover((x, y), screen=True)
        k = kinematics(cc.last_timeline.moves(), start=start)  # the plan that was just played
        print(f"{k.distance:6.0f}px in {k.duration:.2f}s  peak {k.peak_speed:5.0f}px/s at "
              f"{k.time_to_peak:.0%}  straightness {k.straightness:.3f}  submovements {k.speed_peaks}")
