"""PROVISIONAL. Made-up settings for three different kinds of factory. Nothing in them is real."""

import json
from pathlib import Path

FACTORIES = {file.stem: json.loads(file.read_text()) for file in sorted(Path(__file__).parent.glob("*.json"))}
