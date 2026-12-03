"""Download real OBDb signal sets and test cases used as test fixtures.

Run with the project venv: ``.venv/bin/python scripts/fetch_fixtures.py``.
The OBDb data is CC BY-SA 4.0 (see docs/ATTRIBUTION.md). Only the files used by the
tests are fetched; nothing is shipped with the integration.
"""

from __future__ import annotations

import json
from pathlib import Path
import urllib.request

import yaml

RAW = "https://raw.githubusercontent.com/OBDb"
API = "https://api.github.com/repos/OBDb"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "obdb"

REPOS = {
    "Hyundai-Elantra": "2009",
    "Ford-Mustang-Mach-E": "2021",
    "Volkswagen-ID.4": None,
    "SAEJ1979": None,
}


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for repo, year in REPOS.items():
        data = get(f"{RAW}/{repo}/main/signalsets/v3/default.json")
        (OUT / f"{repo}.default.json").write_bytes(data)
        if year is None:
            continue
        tree = json.loads(get(f"{API}/{repo}/git/trees/main?recursive=1"))
        prefix = f"tests/test_cases/{year}/commands/"
        cases: dict[str, list] = {}
        for item in tree["tree"]:
            path = item["path"]
            if path.startswith(prefix) and path.endswith(".yaml"):
                doc = yaml.safe_load(get(f"{RAW}/{repo}/main/{path}"))
                cases[doc["command_id"]] = doc["test_cases"]
        (OUT / f"{repo}.test_cases.json").write_text(
            json.dumps(cases, indent=1, sort_keys=True)
        )
        print(repo, len(cases), "command test files")


if __name__ == "__main__":
    main()
