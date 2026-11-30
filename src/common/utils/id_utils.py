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

"""Module for ID utilities."""

import functools
import importlib.machinery
import importlib.metadata
import keyword
import os
import pathlib
import re
import sys
import threading
from collections.abc import Mapping, Sequence
from typing import Final

RESERVED_NAMESPACE_NAMES: Final[frozenset[str]] = (
    frozenset(sys.stdlib_module_names)
    | frozenset(sys.builtin_module_names)
    | {
        "common",
        "tools",
        "data_modules",
        "dataform_includes",
        "tests",
    }
)
BUILTIN_CORTEX_NAMESPACES: Final[frozenset[str]] = frozenset(
    {
        "cortex",
        "cortex_samples",
        "cortex_v6_compatibility",
    }
)
_NAMESPACE_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PEP503_NORMALIZE_RE: Final[re.Pattern[str]] = re.compile(r"[-_.]+")


def _normalize_dist_name(dist_name: str) -> str:
    """Normalizes a Python distribution name according to PEP 503."""
    return _PEP503_NORMALIZE_RE.sub("-", dist_name).lower()


def _is_core_importer_module(name: str) -> bool:
    """Returns True if ``name`` is handled by CPython's BuiltinImporter or FrozenImporter."""
    return (
        importlib.machinery.BuiltinImporter.find_spec(name) is not None
        or importlib.machinery.FrozenImporter.find_spec(name) is not None
    )


def sys_path_cache_key() -> tuple[str, ...]:
    """Returns ``sys.path`` normalized via ``os.path.abspath`` against ``os.getcwd()``."""
    return tuple(os.path.abspath(p) for p in sys.path)


def is_unreserved_python_identifier(name: str) -> bool:
    """Returns whether ``name`` is a valid identifier outside stdlib/Cortex reserved packages."""
    return (
        isinstance(name, str)
        and bool(name)
        and bool(_NAMESPACE_NAME_PATTERN.match(name))
        and name.isidentifier()
        and not keyword.iskeyword(name)
        and name not in RESERVED_NAMESPACE_NAMES
        and not _is_core_importer_module(name)
    )


@functools.lru_cache(maxsize=1)
def _builtin_cortex_namespaces() -> frozenset[str]:
    """Returns shipped Cortex namespace names across wheel and checkout layouts."""
    data_modules_dir = pathlib.Path(__file__).resolve().parents[2] / "data_modules"
    if not data_modules_dir.is_dir():
        return BUILTIN_CORTEX_NAMESPACES
    on_disk = frozenset(
        child.name
        for child in data_modules_dir.iterdir()
        if (
            child.is_dir()
            and not child.name.startswith(".")
            and not child.name.startswith("_")
            and child.name != "__pycache__"
            and is_unreserved_python_identifier(child.name)
        )
    )
    return BUILTIN_CORTEX_NAMESPACES | on_disk


_ns_ep_cache: tuple[tuple[str, ...], object, tuple[importlib.metadata.EntryPoint, ...]] | None = (
    None
)


def _cached_namespace_entry_points() -> tuple[importlib.metadata.EntryPoint, ...]:
    """Returns ``cortex.namespaces`` entry points cached per ``(sys_path_cache_key, callable)``."""
    global _ns_ep_cache
    sys_path_snapshot = sys_path_cache_key()
    ep_callable = importlib.metadata.entry_points
    cached = _ns_ep_cache
    if cached is not None and cached[0] == sys_path_snapshot and cached[1] is ep_callable:
        return cached[2]
    resolved = tuple(ep_callable(group="cortex.namespaces"))
    _ns_ep_cache = (sys_path_snapshot, ep_callable, resolved)
    return resolved


_builder_ep_cache: (
    tuple[tuple[str, ...], object, tuple[importlib.metadata.EntryPoint, ...]] | None
) = None


def cached_builder_entry_points() -> tuple[importlib.metadata.EntryPoint, ...]:
    """Returns ``cortex.builders`` entry points cached per ``(sys_path_cache_key, callable)``."""
    global _builder_ep_cache
    sys_path_snapshot = sys_path_cache_key()
    ep_callable = importlib.metadata.entry_points
    cached = _builder_ep_cache
    if cached is not None and cached[0] == sys_path_snapshot and cached[1] is ep_callable:
        return cached[2]
    resolved = tuple(ep_callable(group="cortex.builders"))
    _builder_ep_cache = (sys_path_snapshot, ep_callable, resolved)
    return resolved


_pkg_dists_cache: tuple[tuple[str, ...], object, Mapping[str, Sequence[str]]] | None = None


def _installed_packages_distributions() -> Mapping[str, Sequence[str]]:
    """Returns ``packages_distributions()`` cached per ``(sys_path_cache_key, callable)``."""
    global _pkg_dists_cache
    sys_path_snapshot = sys_path_cache_key()
    pd_callable = importlib.metadata.packages_distributions
    cached = _pkg_dists_cache
    if cached is not None and cached[0] == sys_path_snapshot and cached[1] is pd_callable:
        return cached[2]
    resolved = pd_callable()
    _pkg_dists_cache = (sys_path_snapshot, pd_callable, resolved)
    return resolved


_ep_cache_epoch: int = 0
_id_cache_lock = threading.RLock()


def get_entry_point_cache_epoch() -> int:
    """Returns a monotonic epoch incremented whenever entry-point caches are cleared."""
    return _ep_cache_epoch


def clear_id_utils_caches() -> None:
    """Clears cached ``importlib.metadata`` entry-point and distribution lookups."""
    global _ns_ep_cache, _builder_ep_cache, _pkg_dists_cache, _ep_cache_epoch
    with _id_cache_lock:
        _ns_ep_cache = None
        _builder_ep_cache = None
        _pkg_dists_cache = None
        _ep_cache_epoch += 1


def is_valid_namespace_name(name: str) -> bool:
    """Returns whether ``name`` is a valid, unreserved top-level Cortex namespace name.

    Blocks Python keywords, stdlib modules, internal Cortex package names, and installed
    third-party top-level packages (e.g., ``google``, ``yaml``, ``pydantic``, ``sqlglot``,
    ``pytest``), while allowing built-in ``src/data_modules/*`` namespaces and distributions
    explicitly advertising ``name`` under ``cortex.namespaces`` entry points.
    """
    if not is_unreserved_python_identifier(name):
        return False

    if name in _builtin_cortex_namespaces():
        return True

    pkg_dists = _installed_packages_distributions()
    if name in pkg_dists:
        matching_eps = [ep for ep in _cached_namespace_entry_points() if ep.name == name]
        if not matching_eps:
            return False
        ep_dist_names = {
            _normalize_dist_name(dist.name)
            for ep in matching_eps
            if (dist := getattr(ep, "dist", None)) is not None
            and isinstance(dist.name, str)
            and dist.name
        }
        owner_dists = {_normalize_dist_name(d) for d in pkg_dists[name] if isinstance(d, str) and d}
        if not owner_dists or not (owner_dists <= ep_dist_names):
            return False

    return True


def normalize_id(id: str) -> str:
    """Normalize the special characters and seprators of an id string to
    comply with Cloud APIs format rules.

    Args:
        id_str: The id string to normalize.

    Returns:
        The normalized id string.
    """

    normalized_id = re.sub(r"[^A-Za-z0-9]", "-", id.lower())

    # Remove leading hyphens
    normalized_id = normalized_id.lstrip("-")

    # Remove trailing hyphens
    normalized_id = normalized_id.rstrip("-")

    return normalized_id


def sanitize_bq_identifier(identifier: str) -> str:
    """Sanitizes an identifier string for BigQuery and Dataform compatibility.

    Replaces all non-alphanumeric and non-underscore characters with an underscore.

    Args:
        identifier: The raw identifier string.

    Returns:
        The sanitized identifier string safe for BigQuery dataset and table names.
    """
    return re.sub(r"[^a-zA-Z0-9_]", "_", identifier)


def pascal_to_snake(name: str) -> str:
    """Converts a PascalCase string to snake_case.

    Handles standard camel/Pascal casing and digits.

    Args:
        name: The PascalCase string to convert.

    Returns:
        The converted snake_case string.

    Examples:
        CampaignMember -> campaign_member
        CaseComment -> case_comment
        OpportunityLineItem -> opportunity_line_item
        PricebookEntry -> pricebook_entry
        Pricebook2 -> pricebook2
        Account_Custom -> account_custom
        My_Custom_Object__c -> my_custom_object__c
    """
    s = re.sub(r"([a-zA-Z0-9])([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s).lower()
