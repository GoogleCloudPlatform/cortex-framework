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

"""Single source of truth for the Cortex Framework version across the codebase."""

import importlib.metadata
import logging
import pathlib
import re
import tomllib
from typing import Final

logger = logging.getLogger(__name__)

_CORTEX_PACKAGE_NAME: Final[str] = "cortex"
CORTEX_FRAMEWORK_VERSION_LABEL_KEY: Final[str] = "cortex-framework-version"
_FALLBACK_VERSION: Final[str] = "7.0.0"
_INVALID_LABEL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9_-]+")


def get_cortex_version() -> str:
    """Returns the current Cortex Framework version from pyproject.toml or package metadata.

    Returns:
        The semantic version string (e.g., '7.1.0.dev1' or '7.0.0').
    """
    pyproject_path = pathlib.Path(__file__).resolve().parents[3] / "pyproject.toml"
    if pyproject_path.is_file():
        try:
            with open(pyproject_path, "rb") as f:
                data = tomllib.load(f)
            version = data.get("project", {}).get("version")
            if isinstance(version, str) and version.strip():
                return version.strip()
        except (OSError, tomllib.TOMLDecodeError) as e:
            logger.debug("Could not read version from '%s': %s", pyproject_path, e)

    try:
        return importlib.metadata.version(_CORTEX_PACKAGE_NAME)
    except importlib.metadata.PackageNotFoundError:
        return _FALLBACK_VERSION


def get_cortex_version_label() -> str:
    """Returns the current Cortex Framework version formatted as a GCP resource label value.

    Returns:
        A lowercase, hyphen-delimited version string valid as a GCP label value (max 63 chars).
    """
    sanitized = _INVALID_LABEL_CHARS_RE.sub("-", get_cortex_version().strip().lower()).strip("-")
    return sanitized[:63] or "unknown"


CORTEX_VERSION: Final[str] = get_cortex_version()
CORTEX_VERSION_LABEL: Final[str] = get_cortex_version_label()
