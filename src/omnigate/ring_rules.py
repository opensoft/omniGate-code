"""The published interface of omniGate's ring rules.

Other components import this module and nothing else from omniGate. The modules
under ``omnigate.rings`` are inner code and can change without notice.

The rules only evaluate made-up examples and inputs. They start no job, grant no
permission and use no network.
"""

from .rings.__main__ import replay
from .rings.compare import Difference, compare, evaluate, independent
from .rings.corpus import collect
from .rings.loader import Invalid
from .rings.reader import run

# Raise this number when an existing user of this module has to change something.
INTERFACE_VERSION = 1

__all__ = [
    "INTERFACE_VERSION",
    "Difference",  # the two readers, or a reader and an example, disagree
    "Invalid",  # an input, an example or the second reader cannot be used
    "collect",  # the shared examples, each with its expected decisions
    "compare",  # stop at the first difference between two reports
    "evaluate",  # check all examples, or one family of them
    "independent",  # the decisions of the second reader, which needs Node.js
    "replay",  # check one raw JSON input and return its decisions
    "run",  # the decisions of the first reader
]
