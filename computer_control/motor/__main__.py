"""Manage saved behavior profiles.

    python -m computer_control.motor list
    python -m computer_control.motor new NAME [--seed N] [--overwrite] [--think]
    python -m computer_control.motor show NAME
    python -m computer_control.motor path
"""

import argparse
import json

from .profiles import default_profile, list_profiles, load_profile, new_profile, profiles_dir

parser = argparse.ArgumentParser(prog="python -m computer_control.motor", description="Saved behavior profiles")
sub = parser.add_subparsers(dest="cmd", required=True)
sub.add_parser("list", help="list saved profiles")
p_new = sub.add_parser("new", help="shuffle a new profile and save it")
p_new.add_argument("name")
p_new.add_argument("--seed", type=int)
p_new.add_argument("--overwrite", action="store_true")
p_new.add_argument("--think", action="store_true", help="enable Hick-Hyman thinking pauses")
p_show = sub.add_parser("show", help="print a profile ('default' is created if missing)")
p_show.add_argument("name")
sub.add_parser("path", help="print the profiles folder")
args = parser.parse_args()

if args.cmd == "list":
    print("\n".join(list_profiles()) or "(no saved profiles)")
elif args.cmd == "new":
    extra = {"think": True} if args.think else {}
    prof = new_profile(args.name, seed=args.seed, overwrite=args.overwrite, **extra)
    print(f"saved {args.name!r} (seed {prof.seed}, throughput {1 / prof.fitts_b:.2f} bits/s) in {profiles_dir()}")
elif args.cmd == "show":
    prof = default_profile() if args.name == "default" else load_profile(args.name)
    print(json.dumps(prof.to_dict(), indent=2))
else:
    print(profiles_dir())
