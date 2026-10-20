"""Make ``mem4`` importable and point at a hermes-agent checkout.

mem4 imports ``agent.memory_provider`` / ``tools.registry`` / ``hermes_constants``
from hermes-agent, so tests need a checkout on sys.path:

    HERMES_REPO=/path/to/hermes-agent pytest
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

hermes = os.environ.get("HERMES_REPO")
if hermes:
    sys.path.insert(0, hermes)
