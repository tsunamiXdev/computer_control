"""Direct action API: observe, then act on element ids or screenshot pixels."""

from computer_control import Controller, Mode

with Controller(mode=Mode.HYBRID) as cc:
    obs = cc.observe()
    print(obs.describe(max_lines=60))
    buttons = obs.find(role="button")
    if buttons:
        print(cc.click(buttons[0].id).summary())
    cc.hotkey("cmd" if cc.capabilities.platform == "macos" else "ctrl", "f")
    cc.type_text("dark mode")
