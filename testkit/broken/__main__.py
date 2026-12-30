"""Start one broken version as a program. It refuses settings for real work on its own."""

import argparse
import json
import sys

from omnigate.service.__main__ import main as serve

from . import ALL, apply


def main():
    parser = argparse.ArgumentParser(prog="python -m testkit.broken", description=__doc__)
    parser.add_argument("name", choices=sorted(ALL))
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--settings", required=True)
    given = parser.parse_args()
    try:
        with open(given.settings, "rb") as file:
            mode = json.load(file)["mode"]
    except (OSError, ValueError, KeyError, TypeError):
        mode = None
    # Checked here and not in the service, whose own check may be the thing that is broken.
    if mode != "standalone-test":
        print(f"the broken version {given.name!r} did not start: mode: it is for standalone tests only", file=sys.stderr)
        return 2
    apply(given.name)
    print(f"This version is broken on purpose: it {ALL[given.name].what}.", file=sys.stderr)
    return serve(["serve", "--settings", given.settings])


if __name__ == "__main__":
    sys.exit(main())
