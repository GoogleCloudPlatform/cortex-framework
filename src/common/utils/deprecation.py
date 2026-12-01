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

"""Canonical single-owner helper for caller-attributed DeprecationWarning emission."""

from __future__ import annotations

import os
import pathlib
import warnings
from typing import Final

import pydantic
import pydantic_core

_COMMON_ROOT_PREFIX: Final[str] = f"{pathlib.Path(__file__).resolve().parents[1]}{os.sep}"
_SKIP_FILE_PREFIXES: Final[tuple[str, ...]] = (
    _COMMON_ROOT_PREFIX,
    *(
        str(pathlib.Path(pkg_file).resolve().parent)
        for pkg in (pydantic, pydantic_core)
        if (pkg_file := getattr(pkg, "__file__", None))
    ),
)


def warn_deprecated(message: str, *, removal_version: str | None = None) -> None:
    """Emits a ``DeprecationWarning`` attributed to the first frame outside ``src/common/``."""
    full_message = message
    if removal_version and removal_version not in message:
        suffix = "." if not message.endswith(".") else ""
        full_message = f"{message}{suffix} Scheduled for removal in Cortex {removal_version}."
    warnings.warn(full_message, DeprecationWarning, skip_file_prefixes=_SKIP_FILE_PREFIXES)
