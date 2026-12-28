# computer_control

Adapter-style computer control for Python: one action API for mouse, keyboard and
accessibility, with swappable platform backends and swappable AI models.

Design notes and the DeepSeek Harness analysis it builds on: see the project's
"DSH computer use: architecture analysis" doc.

## Install

```sh
pip install -e ".[macos,deepseek]"      # macOS
pip install -e ".[windows,deepseek]"    # Windows
pip install -e ".[linux,deepseek]"      # Linux (see "Linux" below for the system packages)
pip install -e ".[dev]" && pytest       # tests (run anywhere, no desktop needed)
pip install -e ".[macos,deepseek,mcp]"  # add the MCP server (see "MCP server" below)
```

macOS: grant **Accessibility** and **Screen Recording** to the app that runs Python (Terminal,
iTerm, VS Code) in System Settings > Privacy & Security, then restart that app.
`MacOSBackend.request_permissions()` shows the prompts.

## Linux

`LinuxBackend` picks the session from `XDG_SESSION_TYPE` (or `WAYLAND_DISPLAY` / `DISPLAY`);
`LinuxBackend(session="x11" | "wayland")` forces one.

```sh
# Debian/Ubuntu: AT-SPI accessibility comes from the distribution, not pip
sudo apt install python3-gi gir1.2-atspi-2.0 xclip        # Wayland: wl-clipboard instead of xclip
python3 -m venv --system-site-packages .venv && . .venv/bin/activate
pip install -e ".[linux,deepseek]"
python examples/linux_smoke_test.py --no-agent           # real-desktop check, writes smoke_report_linux.md
```

| Layer | X11 | Wayland |
|---|---|---|
| Pointer and keyboard | XTEST (python-xlib): real cursor; any character, by remapping a spare keycode when the layout lacks it | `/dev/uinput` virtual keyboard + absolute pointer; needs write access; US-layout typing (use `paste` for other characters); cursor position is the last one sent |
| Screenshots | `mss` | `grim` (Sway, Hyprland), `gnome-screenshot` or `spectacle` (KDE) if installed |
| Windows | EWMH list and activation (`_NET_ACTIVE_WINDOW`) | listed through AT-SPI; activating another app's window is not allowed by Wayland |
| Accessibility | AT-SPI: press, toggle, set value, select, expand, focus | AT-SPI; element bounds may be window-relative, so pixel clicks on elements are X11-only |
| Clipboard (`paste`) | `xclip` or `xsel` | `wl-copy` |
| Ctrl+Shift+P stop | `XGrabKey` on the root window (reserved while running, like Windows) | reads `/dev/input/event*` (root or the `input` group); otherwise an XWayland grab that only fires while an X11 app is focused, with a warning |

Wayland input access, once (then log out and in):

```sh
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/60-ccm-uinput.rules
sudo usermod -aG input "$USER"
```

Accessibility trees: GTK, GNOME and LibreOffice apps expose them by default. Qt apps need
`QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`; Chromium and Electron apps need `--force-renderer-accessibility`.

## Layers

```
computer_control
├── Controller          action API, input modes, routes, fallback, held-input cleanup
├── Observation         screenshot + accessibility tree + visual elements, one coordinate frame
├── backends/           Backend ABC; windows.py, macos.py, linux.py (+ _x11, _uinput, _atspi), fake.py
├── vision.py           VisualDetector protocol, OcrDetector, tree/visual merge
├── motor/              how input is shaped: MotorProfile, DirectMotor / AdvancedMotor, timelines,
│                       event-order validator, player, kinematics
├── metrics/            measurement framework: recordings, motion features, descriptive reports
├── killswitch.py       Ctrl+Shift+P emergency stop
├── generation/         GenerationAdapter ABC; DeepSeekAdapter (default), AnthropicAdapter, ScriptedAdapter
└── agent.py            natural-language observe → act → verify loop
```

## Modes: detection and action

The workflow has two halves, each with its own mode: **detection** (reading and interpreting
the screen) and **action** (pointer and keyboard operations).

| Mode | Detection reads | Action uses |
|---|---|---|
| `background` | accessibility tree only, no screenshot | accessibility actions only (press, toggle, set value, select, expand) |
| `pixel` | screenshot plus visual detection, no tree | real mouse and keyboard only |
| `hybrid` | tree first; screenshot and visual detection only when the tree is missing or thin, or on request | accessibility first, then pointer/keyboard when a route fails or times out |

Defaults: **detection `hybrid`, action `pixel`** (see, then act with the real mouse and keyboard).

```python
Controller()                                           # detection hybrid, action pixel
Controller(mode="hybrid")                              # both halves hybrid
Controller(detection="background", action="hybrid")    # read via accessibility, act hybrid
```

Hybrid detection skips the screenshot when the tree has at least `min_actionable` (default 3)
usable controls: labelled or settable, not counting the title bar's buttons. That saves the
capture, the image upload and the model's image processing on most steps. When the tree lacks
something (canvas, images, unlabelled controls), ask for the pixels:

```python
cc.observe()                  # tree; screenshot only as fallback
cc.observe(screenshot=True)   # tree and screenshot; needed before pixel coordinates
cc.observe(screenshot=False)  # never a screenshot
```

The agent's and the MCP server's `observe` tools take the same `screenshot` option.

### Runtime commands

```python
cc.set_mode("action", "hybrid")        # layer: detection|perception, action|motor, both|all
cc.set_mode("perception", "background")
cc.set_motor("advance-movement")       # or "direct"; profile=... picks a saved profile
cc.create_profile("qa-1")              # shuffle + save a behavior profile, and switch to it
cc.load_profile("qa-1")                # switch to a saved profile ("default" if no name)
cc.settings()                          # {"detection": ..., "action": ..., "motor": ..., "profile": ...}
```

Each command returns `settings()`. A mode change applies from the next `observe()` or action.

With background detection there is no screenshot, so targets are element ids; pixel actions click
an element at the centre of its bounds. Pixel detection with background action is allowed but warns,
because visual elements have no accessibility actions.

Only hybrid action mode falls back from one route to another. Background and pixel action modes
try their single route and report the failure; they never borrow the other mode's input. Pixel mode
makes no accessibility calls, and background mode sends no pointer or keyboard input, including
inside `focus_window` (no Alt-key focus unlock on Windows, no `AXRaise` on macOS in pixel mode).
`open_app` and window activation through the OS window manager are allowed in every mode.

## Action API

```python
from computer_control import Controller, Mode

with Controller(mode=Mode.HYBRID) as cc:   # or detection=..., action=...; releases held input on exit
    obs = cc.observe()                     # ids and pixels are valid for this observation only
    print(obs.describe())
    cc.click("e12")                        # element id
    obs = cc.observe(screenshot=True)      # pixel targets need a screenshot
    cc.click((640, 300))                   # pixels of obs.screenshot
    cc.double_click("e7"); cc.right_click("e7"); cc.middle_click((10, 10))
    cc.drag((100, 100), (400, 100)); cc.scroll(-3, at="e20"); cc.hover("e5")
    cc.type_text("hello", "e9"); cc.set_value("e9", "hello"); cc.paste("long text")
    cc.press("tab", ["shift"]); cc.hotkey("ctrl", "s")
    cc.key_down("shift"); cc.mouse_down(); cc.mouse_up(); cc.key_up("shift")
    cc.invoke("e3", "toggle")              # accessibility only, never moves the pointer
    cc.open_app("Notes"); cc.list_windows(); cc.focus_window("1234")
```

Every action returns an `ActionResult` naming the route that delivered it and any routes that
failed first; `cc.log` keeps them all. Errors carry stable codes (`STALE_OBSERVATION`,
`UNSUPPORTED`, `ALL_ROUTES_FAILED`...).

## Motor layer: advanced movement

Perception decides *what* to act on; the motor layer decides *how the hand moves*. Every pointer
and keyboard route asks the controller's motor for a timed plan, checks it, then plays it.

```python
from computer_control import Controller
from computer_control.motor import MotorProfile

profile = MotorProfile.sample(seed=7)            # a reproducible profile built in code
with Controller(motor=profile) as cc:            # or motor="advance-movement" for the saved default
    obs = cc.observe()
    cc.click(obs.find("OK")[0].id)
```

* `motor="direct"` (default): the original exact, instant input.
* **Saved behavior profiles.** A profile is one consistent set of operating habits; each action
  varies around it (jitter), but the habits stay the same across sessions because it is saved:

  ```python
  from computer_control import Controller, new_profile, load_profile, list_profiles

  Controller(motor="advance-movement")        # loads the saved "default" profile (created on first use)
  new_profile("careful", think=True)          # shuffle a new profile and save it by name
  Controller(profile="careful")               # same as motor="advance-movement" with load_profile("careful")
  load_profile("careful")                     # the MotorProfile itself; list_profiles() lists names
  ```

  Profiles are JSON files in a per-user folder, outside the repository: macOS
  `~/Library/Application Support/computer_control/profiles`, Windows
  `%APPDATA%\computer_control\profiles`, Linux `~/.config/computer_control/profiles` (set
  `COMPUTER_CONTROL_HOME` to move it). From a shell:
  `python -m computer_control.motor list | new NAME [--seed N] [--think] | show NAME | path`.
  `new_profile` never replaces an existing name unless `overwrite=True`.
* Where it applies: every pointer and keyboard route, so all actions in `pixel` action mode, and
  in `hybrid` mode the actions that go through the pointer or keyboard (no accessibility action,
  or the accessibility route failed). `background` mode sends no pointer or keyboard input, so
  the motor layer is never used there.
* **Movement:** superposed minimum-jerk submovements (Flash & Hogan 1985; Meyer et al. 1988):
  a slightly bowed ballistic reach that usually lands a little short, then a small correction.
  Duration follows Fitts's law, MT = a + b·log2(D/W + 1), with W measured along the approach
  direction. Sampled at 125 Hz, with a small tremor during motion.
* **Aim:** the landing point is a 2D Gaussian around the target's center, its spread scaled to
  the target's width and height and kept inside the target. Raw points get a pixel or two.
* **Event ordering:** `motor.validate` rejects plans a person could not produce (release before
  press, moving during a plain click, double-click gaps beyond the OS limit, keys left held).
* **Thinking time (optional):** `MotorProfile(think=True)` adds a Hick-Hyman pause,
  a + b·log2(n + 1), where n is the number of actionable elements in the latest observation.
* **Timing:** click hold, dwell, double-click gap, key hold, modifier lead, typing rhythm and
  wheel cadence come from the profile; see `motor/profile.py` for every field.
* The route time limit is extended by each plan's own length, and Ctrl+Shift+P stops a plan
  between two samples and releases anything it pressed.

## Measuring motion: `computer_control.metrics`

A measurement framework for the input CCM produces. It records input, extracts features and
reports their distributions. It describes; it does not score or judge "human or not", and no
human data is collected, so the numbers have no ground truth behind them. Published human
values appear in reports as literature context only.

```python
from computer_control import Controller
from computer_control.backends import default_backend
from computer_control.metrics import RecordingBackend, save, summarize

rec = RecordingBackend(default_backend())          # logs every primitive with its send time
with Controller(rec, motor="advance-movement") as cc:
    ...                                            # any actions
save(rec.records, "session.jsonl")
print(summarize(rec.records, targets=cc.click_targets).to_markdown())
```

`from_timeline(cc.last_timeline)` measures a plan without running it, and
`python -m computer_control.metrics session.jsonl [--json]` reports a saved recording.

| group | features |
|---|---|
| movements | duration, distance, path length, straightness, max deviation, peak/mean speed, speed CV, time to peak, end ratio (braking), submovements, log dimensionless jerk, turn mean and entropy, curvature entropy, fast turns, micro-structure energy, tremor RMS, teleports, periodicity |
| clicks | hold, dwell, multi-click gap, travel while down, pre-press speed, landing offset from the target center (px and share of size), zero-duration clicks |
| Fitts | index of difficulty, movement time, throughput, MT-vs-ID regression (clicks with known targets) |
| keyboard | hold, flight, inter-key interval, rhythm entropy, interval CV, multi-character events |
| scrolling | notch interval, notches per burst, pauses, reversals, step sizes |
| ordering | impossible steps, zero-time pairs, simultaneous events, smallest gap, drags, inputs held at the end |

## Emergency stop: Ctrl+Shift+P

Running computer_control takes over the mouse and keyboard. Press **Ctrl+Shift+P** at any time
to stop it: every later action raises `EmergencyStop` before it reaches the OS, held keys and
buttons are released, long typing and drags stop midway, and the Agent ends its run. Call
`cc.kill_switch.reset()` to continue.

* Windows: a `RegisterHotKey` listener (Ctrl+Shift+P is reserved for this while Python runs).
* macOS: a listen-only event tap; needs the Accessibility permission. On macOS, press Control,
  not Command.
* Linux X11: an `XGrabKey` on the root window (reserved while Python runs). Linux Wayland: reads
  the keyboards in `/dev/input` (root or the `input` group), because Wayland has no global hotkeys.
* `Controller(kill_switch=False)` turns it off; `kill_switch=KillSwitch()` gives a private switch
  (`trip()` stops it from code).

## Natural language

```python
from computer_control import Controller
from computer_control.agent import Agent
result = Agent(Controller()).run("Open System Settings and set dark mode")   # DeepSeek by default

from computer_control.generation import load_adapter
Agent(Controller(), load_adapter("anthropic")).run("...")                     # Claude instead
```

`Agent` options: `max_turns`, `max_seconds`, `confirm=callable` (approve each action),
`dry_run=True`, `on_step=callable`. Run `examples/agent_demo.py` from a terminal.

Models (the `generation` submodule):

| Provider | Default model | Key |
|---|---|---|
| `deepseek` (default) | `deepseek-flash` (accepts screenshots) | `DEEPSEEK_API_KEY` in the environment or `.env` |
| `anthropic` | `claude-opus-5-5` | `ant auth login`, or `ANTHROPIC_API_KEY` |

Override with `CC_GENERATION_PROVIDER` and `DEEPSEEK_MODEL` in `.env`. Keep `.env` out of git
(it's in `.gitignore`).

### Writing a model adapter

```python
from computer_control.generation import GenerationAdapter, GenerationRequest, GenerationResult

class MyAdapter(GenerationAdapter):
    name = "mine"
    def generate(self, request: GenerationRequest) -> GenerationResult: ...
    def image_size(self, w, h): return (w, h)   # size your model sees images at
```

`adapter.complete("prompt")` gives one-shot text for simple use.

### Writing a backend

Subclass `backends.base.Backend` and implement the primitives (`mouse_move`, `mouse_button`,
`scroll`, `key`, `screenshot`...). Accessibility methods are optional; without them the
backend works in pixel mode.

## MCP server

CCM ships as an MCP server, so Claude Code, Claude Desktop or any MCP client can observe the screen
and drive the mouse, keyboard and apps through it. It runs on stdio:

```sh
pip install -e ".[macos,deepseek,mcp]"        # Windows: ".[windows,deepseek,mcp]", Linux: ".[linux,deepseek,mcp]"
python -m computer_control.mcp --help         # also installed as the `computer-control-mcp` command
```

### Register it

Use the Python of the environment you installed into (the `.venv` in the repo), with a full path.

**Claude Code** (`--scope user` makes it available in every project):

```sh
# macOS and Linux
claude mcp add --scope user ccm -- /path/to/repo/.venv/bin/python -m computer_control.mcp --env-file /path/to/repo/.env
# Windows (PowerShell)
claude mcp add --scope user ccm -- D:\path\to\repo\.venv\Scripts\python.exe -m computer_control.mcp --env-file D:\path\to\repo\.env
```

Check it with `claude mcp list`, or `/mcp` inside Claude Code.

**Claude Desktop**: add it to `claude_desktop_config.json` (Settings > Developer > Edit Config;
macOS `~/Library/Application Support/Claude/`, Windows `%APPDATA%\Claude\`), then restart
Claude Desktop:

```json
{
  "mcpServers": {
    "ccm": {
      "command": "/path/to/repo/.venv/bin/python",
      "args": ["-m", "computer_control.mcp", "--env-file", "/path/to/repo/.env"]
    }
  }
}
```

On Windows use `"D:\\path\\to\\repo\\.venv\\Scripts\\python.exe"` (JSON needs doubled backslashes).

macOS permissions belong to the app that starts the server: grant **Accessibility** and **Screen
Recording** to Claude Desktop, or to the terminal that runs Claude Code, then restart it.

On Linux, Claude Code is the supported client (register it with the `claude mcp add` line above).
Claude Desktop has no official Linux build; community builds read `~/.config/Claude/claude_desktop_config.json`.
The server needs the desktop session's environment (`DISPLAY` or `WAYLAND_DISPLAY`, and
`DBUS_SESSION_BUS_ADDRESS` for AT-SPI), which it inherits when the client starts from that session.
Install into a venv made with `--system-site-packages` so the AT-SPI bindings from apt are visible
(see "Linux" above); on Wayland the uinput and `/dev/input` access described there applies too.

### Options

| Option | Effect |
|---|---|
| `--mode`, `--detection`, `--action` | starting modes (default: detection `hybrid`, action `pixel`) |
| `--motor direct\|advance-movement`, `--profile NAME` | starting motor and saved behavior profile |
| `--env-file PATH` | `.env` with `DEEPSEEK_API_KEY` etc. for `run_task` (default: nearest `.env` from the working directory) |
| `--no-agent` | don't offer `run_task` |
| `--max-image-edge N` | shrink screenshots to N pixels on the long edge before sending (default 1568; 0 = full size) |
| `--backend fake` | record input instead of sending it, to try the server safely |

### Tools

| Group | Tools |
|---|---|
| Status and screen | `get_status`, `observe` (text tree; screenshot when the tree is thin or `screenshot=true`), `list_windows`, `cursor_position`, `screen_size` |
| Pointer | `click` (count 1-3, button, modifiers), `hover`, `drag`, `scroll`, `mouse_down`, `mouse_up` |
| Keyboard | `type_text`, `press`, `hotkey`, `key_down`, `key_up`, `paste` |
| Accessibility | `set_value`, `invoke` |
| Apps and windows | `open_app`, `focus_window`, `wait` |
| Modes | `set_mode(layer, mode)`: layer `detection`/`perception`, `action`/`motor` or `both`; mode `background`/`pixel`/`hybrid` |
| Motor and profiles | `set_motor`, `list_profiles`, `show_profile`, `create_profile`, `load_profile` |
| Natural language | `run_task(goal)`: CCM's own agent (DeepSeek by default) plans and runs the whole task |

Targets are element ids from the latest `observe` (`e12`, `v3`), or `x`/`y` in pixels of the
latest `observe` image (the server maps them back if it shrank the image). Mode rules are the
library's: fallback across routes only in hybrid action mode.

**Emergency stop:** the Ctrl+Shift+P listener runs for the server's whole life. Once pressed, every
tool except `get_status` fails with `EMERGENCY_STOP` and there is deliberately no tool to undo it:
restart the server (`/mcp` > reconnect in Claude Code, or restart Claude Desktop) to resume.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the commit convention (Conventional Commits) and the multi-machine sync workflow.

## Status

- Core, agent loop and generation layer: covered by tests using `FakeBackend` and `ScriptedAdapter`.
- `windows.py` and `macos.py`: written against the Win32/UI Automation and Quartz/AX APIs,
  **not yet run on real machines**.
- `linux.py`: X11 tested end to end under Xvfb with openbox and AT-SPI, locally and in CI (the
  `linux-desktop` job: pointer, keyboard incl. Unicode, screenshots, windows, AT-SPI tree and
  actions, clipboard, advanced movement, Ctrl+Shift+P, MCP server over stdio). **Not yet run on a
  real Linux desktop**, and the Wayland path (uinput, screenshot tools, evdev stop) is untested.
- Windows background mode depends on each app exposing UI Automation patterns; controls without
  them raise `UNSUPPORTED` in background mode.
