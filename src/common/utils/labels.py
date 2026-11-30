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

"""Utility for managing standard BigQuery labels across modules."""

import hashlib
import re
from collections.abc import Mapping
from typing import Final

LABEL_MODULE_CATEGORY: Final[str] = "module_category"
LABEL_MODULE_TYPE: Final[str] = "module_type"
LABEL_NAMESPACED_MODULE_TYPE: Final[str] = "namespaced_module_type"
LABEL_MODULE_ID: Final[str] = "module_id"
CORTEX_FRAMEWORK_CREATED_LABEL: Final[str] = "cortex_framework_created"

# Legacy hyphenated key kept so data products synced by earlier releases stay managed.
LEGACY_CORTEX_FRAMEWORK_CREATED_LABEL: Final[str] = "cortex-framework-created"

MAX_LABEL_VALUE_LENGTH: Final[int] = 63
MAX_LABELS_PER_RESOURCE: Final[int] = 64
LABEL_HASH_SUFFIX_LENGTH: Final[int] = 8
_LABEL_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_INVALID_LABEL_VALUE_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9_-]")


def validate_label_key(key: str) -> str:
    """Validates that a BigQuery label key conforms to ^[a-z][a-z0-9_-]{0,62}$.

    Args:
        key: Candidate label key string.

    Returns:
        The validated key string.

    Raises:
        ValueError: If the key does not match BigQuery's label key constraints.
    """
    if not _LABEL_KEY_RE.match(key):
        raise ValueError(
            f"Invalid BigQuery label key '{key}': must be 1 to 63 characters, start with a "
            "lowercase letter, and contain only lowercase letters, digits, underscores, or hyphens."
        )
    return key


def sanitize_label_value(value: str) -> str:
    """Sanitizes and truncates a string to a valid BigQuery label value (^[a-z0-9_-]{0,63}$).

    Converts uppercase letters to lowercase, replaces any character outside
    ``[a-z0-9_-]`` (such as ``.``) with ``_``, and preserves values of 63
    characters or fewer verbatim. Values exceeding 63 characters are clamped
    deterministically to a 54-character prefix plus an underscore and an
    8-character SHA-256 hex digest suffix (63 characters total).

    Args:
        value: Raw label value string.

    Returns:
        A BigQuery-compliant label value of at most 63 characters.
    """
    sanitized = _INVALID_LABEL_VALUE_CHARS_RE.sub("_", value.lower())
    if len(sanitized) <= MAX_LABEL_VALUE_LENGTH:
        return sanitized
    digest = hashlib.sha256(sanitized.encode("utf-8")).hexdigest()[:LABEL_HASH_SUFFIX_LENGTH]
    prefix_len = MAX_LABEL_VALUE_LENGTH - LABEL_HASH_SUFFIX_LENGTH - 1
    return f"{sanitized[:prefix_len]}_{digest}"


def sanitize_labels(labels: Mapping[str, str | None]) -> dict[str, str]:
    """Validates label keys and total count, and returns a copy with sanitized values."""
    non_null_items = [(str(k), str(v)) for k, v in labels.items() if v is not None]
    if len(non_null_items) > MAX_LABELS_PER_RESOURCE:
        raise ValueError(
            f"Too many BigQuery labels ({len(non_null_items)}): a resource may have at most "
            f"{MAX_LABELS_PER_RESOURCE} labels."
        )
    return {validate_label_key(k): sanitize_label_value(v) for k, v in non_null_items}


# Retired or legacy framework-managed label keys stripped when merging existing labels.
DEPRECATED_FRAMEWORK_LABEL_KEYS: frozenset[str] = frozenset(
    {
        "cortex_framework_version",
        "cortex-framework-version",
        LEGACY_CORTEX_FRAMEWORK_CREATED_LABEL,
    }
)


def with_framework_labels(labels: Mapping[str, str] | None = None) -> dict[str, str]:
    """Attaches the Cortex Framework ownership label to a labels mapping.

    Args:
        labels: Optional base labels dictionary or mapping.

    Returns:
        A new dictionary containing the base labels and the framework created label.
    """
    merged = dict(labels or {})
    merged[CORTEX_FRAMEWORK_CREATED_LABEL] = "true"
    return merged


def merge_with_existing_labels(
    existing_labels: Mapping[str, str] | None = None,
    managed_labels: Mapping[str, str] | None = None,
    *,
    include_framework_created: bool = True,
) -> dict[str, str]:
    """Merges manifest/framework labels over existing resource labels.

    Preserves user-added custom labels on the existing resource while ensuring
    manifest-defined and framework-managed keys take precedence and deprecated
    framework keys are removed.

    Args:
        existing_labels: Labels currently present on the remote resource.
        managed_labels: Manifest-defined and module-level labels managed by Cortex.
        include_framework_created: Whether to attach ``cortex_framework_created="true"``.

    Returns:
        A new dictionary with preserved custom labels and authoritative managed labels.
    """
    merged = {
        key: value
        for key, value in (existing_labels or {}).items()
        if key not in DEPRECATED_FRAMEWORK_LABEL_KEYS
    }
    overlay = (
        with_framework_labels(managed_labels)
        if include_framework_created
        else dict(managed_labels or {})
    )
    merged.update(overlay)
    return merged


def get_module_labels(
    module_id: str | None = None,
    namespaced_type: str | None = None,
    module_category: str | None = None,
    module_type: str | None = None,
) -> dict[str, str]:
    """Generates a dictionary of standardized labels for a module.

    Args:
        module_id: The ID of the module instance.
        namespaced_type: The fully qualified namespaced type of the module.
        module_category: The category of the module.
        module_type: The unqualified module type.

    Returns:
        A dictionary containing the standardized BigQuery labels (values <= 63 chars).
    """
    labels: dict[str, str] = {}

    if module_category:
        labels[LABEL_MODULE_CATEGORY] = sanitize_label_value(module_category)

    if module_type:
        labels[LABEL_MODULE_TYPE] = sanitize_label_value(module_type)

    if namespaced_type:
        labels[LABEL_NAMESPACED_MODULE_TYPE] = sanitize_label_value(namespaced_type)

    if module_id:
        labels[LABEL_MODULE_ID] = sanitize_label_value(module_id)

    return labels


def get_canonical_module_type(namespaced_type: str | None) -> str | None:
    """Returns the canonical module type from a namespaced type.

    Args:
        namespaced_type: The fully qualified namespaced type of the module.

    Returns:
        The canonical module type.
    """
    if namespaced_type:
        return namespaced_type.split(".")[-1]

    return namespaced_type
