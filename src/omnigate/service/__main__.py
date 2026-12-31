"""`omnigate serve --settings FILE` starts the service for a test."""

import argparse
import json
import logging
import signal
import sys
from threading import Event

from . import canonical
from .app import Running, Service
from .settings import NotStarted, load


def main(argv=None):
    parser = argparse.ArgumentParser(prog="omnigate", description="The omniGate service, for tests only.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="start the service")
    serve.add_argument("--settings", required=True, help="a JSON file with the settings")
    given = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        with open(given.settings, "rb") as file:
            settings = load(canonical.read(file.read()))
        service = Service(settings)
    except (OSError, canonical.Malformed) as fault:
        print(f"omnigate did not start: the settings cannot be read: {fault}", file=sys.stderr)
        return 2
    except NotStarted as fault:
        print(f"omnigate did not start: {fault}", file=sys.stderr)
        return 2
    ending = Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: ending.set())
    running = Running(service)
    print(json.dumps({"listens": running.port, "mode": settings.mode, "key": service.public.hex()}), flush=True)
    ending.wait()
    running.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
