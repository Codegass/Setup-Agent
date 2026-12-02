"""The Workbench knows every SAG check name and every rate band the seal can write.

`webui/src/api/types.ts` types the sealed verdict's `sag_checks` and the rate
bands by hand, and `MeasuredResultBand.tsx` labels each check by its name. A
name or band the Python side can seal and the browser does not list is a row
with an empty label, or a value the types call impossible.
"""

from __future__ import annotations

import re
from pathlib import Path

from sag import verdict_rates
from sag.agent.verdict_dimensions import CHECK_NAMES, TESTS_SWITCHED_OFF_CHECK

WEBUI = Path(__file__).resolve().parents[1] / "webui" / "src"


def _union(source: str, field: str) -> set[str]:
    match = re.search(rf"\b{field}:\s*((?:\"[^\"]+\"\s*\|?\s*)+)", source)
    assert match, f"types.ts no longer declares {field} as a string union"
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def test_the_workbench_types_and_labels_every_check_the_seal_can_write():
    names = {*CHECK_NAMES, TESTS_SWITCHED_OFF_CHECK}
    types = (WEBUI / "api" / "types.ts").read_text(encoding="utf-8")
    band = (WEBUI / "pages" / "detail" / "MeasuredResultBand.tsx").read_text(encoding="utf-8")
    labels_block = band.partition("const CHECK_LABELS")[2].partition("\n}\n")[0]

    assert _union(types, "check") == names
    assert set(re.findall(r'^\s*"([^"]+)":', labels_block, re.MULTILINE)) == names


def test_the_workbench_types_every_rate_band():
    bands = {
        value
        for name, value in vars(verdict_rates).items()
        if name.startswith("BAND_") and isinstance(value, str)
    }
    types = (WEBUI / "api" / "types.ts").read_text(encoding="utf-8")

    assert _union(types, "band") == bands
