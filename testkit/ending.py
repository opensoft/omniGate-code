"""A program of this kit that is asked to end still removes everything that it made.

Without this, `kill PID` would leave the keys of the test and a running PostgreSQL behind. Nothing can
help against `kill -9`. The first line of `--serve` names what remains then.
"""

import signal
from contextlib import contextmanager

ASKED = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


class Now:
    listening = False
    busy = 0            # how many steps are not to be cut in two
    asked = None        # the signal that came meanwhile


def listen():
    """From now on, each of these ends the program from the inside. What is ignored stays so."""
    Now.listening = True
    for name in ASKED:
        if signal.getsignal(name) is not signal.SIG_IGN:
            signal.signal(name, heard)


def heard(number, _):
    if Now.busy:
        Now.asked = number
    else:
        leave(number)


def leave(number):
    last()
    raise SystemExit(128 + number)


def last():
    """The end itself is not interrupted a second time."""
    if Now.listening:
        for name in ASKED:
            signal.signal(name, signal.SIG_IGN)


@contextmanager
def whole():
    """What is made in here is also written down as made, before the program can end."""
    Now.busy += 1
    try:
        yield
    finally:
        Now.busy -= 1
        if Now.asked and not Now.busy:
            leave(Now.asked)    # also when the step failed, because a signal can be the reason for that


@contextmanager
def until_the_end(make):
    """Something that has to be closed, whatever happens after it was made."""
    made = None
    try:
        with whole():
            made = make()
        yield made
    finally:
        last()
        if made is not None:
            made.close()
