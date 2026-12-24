"""Shared test-environment isolation: point HOME/XDG at a per-test temp dir so
no test can read or write the real user configuration (providers, course-memory
and MCP consent settings live under XDG_CONFIG_HOME/grove). Restored on cleanup."""
import os
import tempfile
from pathlib import Path


def isolate_env(case):
    """Call from a TestCase's setUp: redirects HOME/XDG for exactly one test."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    old = dict(os.environ)
    os.environ["XDG_DATA_HOME"] = str(root / "data")
    os.environ["XDG_CONFIG_HOME"] = str(root / "config")
    os.environ["HOME"] = str(root / "home")
    (root / "home").mkdir(parents=True, exist_ok=True)

    def restore():
        os.environ.clear()
        os.environ.update(old)

    case.addCleanup(restore)
    return root
