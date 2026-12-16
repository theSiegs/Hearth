"""Writes upstream.yaml: what the real Family Link integration (HAFamilyLink) offers that the lab's stub must match,
its services' fields (required or not) and the error text Hearth reads, from a local checkout of it.

    python testing/stubs/familylink/refresh_upstream.py <path to HAFamilyLink>

testing/tests/test_stub_drift.py compares the stub with it. Run this when Hearth moves to a newer Family Link.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

import yaml

HERE = Path(__file__).resolve().parent


def main(repo: str) -> None:
    root = Path(repo)
    services = yaml.safe_load((root / "custom_components/familylink/services.yaml").read_text(encoding="utf-8"))
    fields = {
        name: {key: bool((spec or {}).get("required")) for key, spec in ((body or {}).get("fields") or {}).items()}
        for name, body in sorted(services.items())
    }
    source = (root / "custom_components/familylink/__init__.py").read_text(encoding="utf-8")
    # set_daily_limit's error naming the devices that didn't take a limit, as one line with sample devices
    found = re.search(r'f"(Daily limit of \{daily_minutes\} minutes was not applied for )"\s*f"(device\(s\): '
                      r'\{\', \'\.join\(failed\)\}\.)\{hint\} (See the Family Link log for )"\s*"([^"]+)"', source)
    if found is None:
        sys.exit("set_daily_limit's error text wasn't found: look at it by hand")
    sample = (found[1] + found[2] + " " + found[3] + found[4]).replace("{daily_minutes}", "0").replace(
        "{', '.join(failed)}", "devphone01, devtablet01"
    )
    version = subprocess.run(
        ["git", "-C", str(root), "describe", "--tags", "--always"], capture_output=True, text=True
    ).stdout.strip()
    out = {
        "source": f"HAFamilyLink {version}",
        "services": fields,
        "errors": {"set_daily_limit_not_applied": sample},
    }
    header = "# Written by refresh_upstream.py from the real Family Link integration: don't edit by hand\n"
    (HERE / "upstream.yaml").write_text(header + yaml.safe_dump(out, sort_keys=False, width=120), encoding="utf-8")
    print(f"upstream.yaml from {out['source']}: {len(fields)} services")


if __name__ == "__main__":
    main(sys.argv[1])
