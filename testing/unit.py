"""Layer 1 for the lab: Hearth's unit and contract tests (ha_tests/) and the harness's own tests (testing/tests/),
with no network, JUnit into $RESULTS (docs/testing.md).

    python -m testing.unit [pytest args]
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    results = Path(os.environ.get("RESULTS") or ROOT / "testing" / "results")
    results.mkdir(parents=True, exist_ok=True)
    base = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    # ha_tests import each other by name, so they run from their own folder
    code = subprocess.call(
        [*base, f"--junitxml={results / 'unit.xml'}", *argv], cwd=ROOT / "ha_tests"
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
