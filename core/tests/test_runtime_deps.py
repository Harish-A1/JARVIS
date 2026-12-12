"""ADR-0003: the runtime path must not import heavyweight ML frameworks."""

import subprocess
import sys

FORBIDDEN = ("torch", "tensorflow", "transformers", "jax")

CODE = f"""
import sys
from jarvis_core import cli, server, client, assistant
from jarvis_core.backends import build_engines
from jarvis_core.config import Config
for llm in ("mock", "openai"):
    cfg = Config(); cfg.apply_demo(); cfg.llm = llm
    build_engines(cfg)
bad = [m for m in {FORBIDDEN!r} if m in sys.modules]
assert not bad, bad
"""


def test_no_heavy_ml_frameworks_imported():
    r = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
