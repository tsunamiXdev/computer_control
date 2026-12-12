"""python -m computer_control.metrics recording.jsonl [--json]"""

import argparse

from . import load, summarize

parser = argparse.ArgumentParser(description="Describe a recorded input session.")
parser.add_argument("recording", help="JSON Lines file written by computer_control.metrics.save")
parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
args = parser.parse_args()
report = summarize(load(args.recording))
print(report.to_json(indent=2) if args.json else report.to_markdown())
