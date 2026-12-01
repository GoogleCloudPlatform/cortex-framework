# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Guard: metadata tooling must not hard-code module ids or demo dataset names (H-01)."""

from __future__ import annotations

import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
SCANNED_DIRS = [SRC / "common", SRC / "tools"]
# demo.py legitimately generates a demo configuration.
EXCLUDED_FILES = {SRC / "tools" / "demo.py"}

FORBIDDEN = [
    re.compile(r"""["']erp["']"""),
    re.compile(r"""["']sap_raw["']"""),
    re.compile(r"""["']cortex_demo_[a-z0-9_]*["']"""),
    re.compile(r"""["']cortex_(?:products|foundations)["']"""),
    re.compile(r"""["']default-project["']"""),
]


def test_no_hardcoded_module_or_dataset_ids():
    offenders: list[str] = []
    for base in SCANNED_DIRS:
        for path in sorted(base.rglob("*.py")):
            if path in EXCLUDED_FILES:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if any(p.search(code) for p in FORBIDDEN):
                    offenders.append(f"{path.relative_to(SRC)}:{lineno}: {line.strip()}")
    assert not offenders, (
        "Hard-coded module/dataset identifiers found. Resolve them from config or cache "
        "(see common/services/module_resolver.py):\n" + "\n".join(offenders)
    )
