"""Layer 1 for the lab: Hearth's unit and contract tests (ha_tests/) and the harness's own tests (testing/tests/),
with no network, JUnit into $RESULTS (docs/testing.md).

    python -m testing.unit [pytest args]
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    results = Path(os.environ.get("RESULTS") or ROOT / "testing" / "results")
    results.mkdir(parents=True, exist_ok=True)
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    # ~1700 tests that each start a Home Assistant: one after another they take longer than the lab gives the layer,
    # so they run on every core when pytest-xdist is there (testing/requirements.txt)
    parallel = ["-n", "auto"] if importlib.util.find_spec("xdist") is not None and "-n" not in argv else []
    # A test that hangs (a real timer, the network) fails alone with its traceback after this long, instead of
    # the whole run being killed with no name
    timeout = (["--timeout", "120"] if importlib.util.find_spec("pytest_timeout") is not None
               and not any(a.startswith("--timeout") for a in argv) else [])
    # ha_tests import each other by name, so they run from their own folder
    code = subprocess.call(
        [*base, *parallel, *timeout, f"--junitxml={results / 'unit.xml'}", *argv], cwd=ROOT / "ha_tests"
    )
    code |= subprocess.call(
        # The harness's tests are plain pytest: Home Assistant's plugin (autouse async fixtures) stays out
        [*base, "-p", "no:homeassistant", "-p", "no:pytest_homeassistant_custom_component", "-o", "addopts=",
         f"--junitxml={results / 'harness.xml'}", "testing/tests", *argv],
        cwd=ROOT,
    )
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
