"""Run a natural-language task.

    pip install -e ".[macos,deepseek]"      # or [windows,deepseek]
    # DEEPSEEK_API_KEY in .env or the environment (default provider)
    # --provider anthropic uses Claude: ant auth login, or set ANTHROPIC_API_KEY
    python examples/agent_demo.py "Open System Settings and turn on dark mode" --mode hybrid --confirm
"""

import argparse

from computer_control import Controller, Mode
from computer_control.agent import Agent
from computer_control.generation import ADAPTERS, load_adapter


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("goal")
    parser.add_argument("--mode", choices=[m.value for m in Mode], default="hybrid")
    parser.add_argument("--confirm", action="store_true", help="ask before every action")
    parser.add_argument("--dry-run", action="store_true", help="plan and observe, but perform nothing")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--provider", choices=sorted(ADAPTERS), default=None, help="default: deepseek")
    parser.add_argument("--detection", choices=[m.value for m in Mode], default=None)
    parser.add_argument("--action", choices=[m.value for m in Mode], default=None)
    args = parser.parse_args()

    def confirm(call):
        return input(f"Run {call.name} {call.arguments}? [y/N] ").strip().lower() == "y"

    with Controller(mode=args.mode, detection=args.detection, action=args.action) as cc:
        agent = Agent(cc, load_adapter(args.provider), max_turns=args.max_turns, dry_run=args.dry_run,
                      confirm=confirm if args.confirm else None,
                      on_step=lambda s: print(("ok   " if s.ok else "FAIL ") + f"{s.call.name}: {s.output}"))
        result = agent.run(args.goal)
    print(("Done: " if result.success else "Not done: ") + result.summary)


if __name__ == "__main__":
    main()
