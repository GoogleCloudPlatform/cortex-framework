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

"""Pure-Python Dataform config.js and variable fallback serialization helpers."""

import datetime
import decimal
import enum
import json
import math
import pathlib
import uuid
from collections.abc import Mapping
from typing import Any

import pydantic

from common.errors import CortexConfigError


class DataformVar:
    """Wrapper specifying explicit Dataform ``vars[...]`` fallback keys for a config value."""

    def __init__(self, value: Any, fallbacks: list[str]) -> None:
        self.value = value
        self.fallbacks = fallbacks


# Global runtime Dataform vars consumed directly by Dataform includes. Auto-generated leaf
# fallbacks from module/extension configs must never populate these keys in workflow_settings.yaml.
RESERVED_RUNTIME_VARS: frozenset[str] = frozenset(
    {
        "cortex_watermark_override",
        "cortex_lookback_minutes",
        "cortex_full_refresh",
        "cortex_partition_filter_mode",
    }
)


def dict_to_js_with_vars(
    d: Any, path: list[str], collected_vars: dict[str, Any] | None = None
) -> str:
    """Recursively converts Python dictionaries/lists/values into Dataform JS expressions."""
    if collected_vars is None:
        collected_vars = {}

    if isinstance(d, dict):
        items = [
            f"{json.dumps(k)}: {dict_to_js_with_vars(v, path + [k], collected_vars)}"
            for k, v in d.items()
        ]
        return "{\n" + ",\n".join(items) + "\n}"

    if isinstance(d, list):
        items = [dict_to_js_with_vars(v, path + [str(i)], collected_vars) for i, v in enumerate(d)]
        return "[\n" + ",\n".join(items) + "\n]"

    if isinstance(d, DataformVar):
        fallbacks = d.fallbacks
        value = d.value
    else:
        fallbacks = []
        if path:
            leaf = path[-1]
            fallbacks.append("cortex_" + "_".join(path))
            if len(path) > 2:
                fallbacks.append("cortex_" + path[0] + "_" + leaf)
            if len(path) > 1:
                fallbacks.append("cortex_" + leaf)
            fallbacks = [f for f in dict.fromkeys(fallbacks) if f not in RESERVED_RUNTIME_VARS]
        value = d

    for f in fallbacks:
        if f not in collected_vars:
            collected_vars[f] = value

    chain = " || ".join([f"vars[{json.dumps(v)}]" for v in fallbacks])

    if not chain:
        return json.dumps(value)

    if isinstance(value, bool):
        return f'((v => v === "true" ? true : v === "false" ? false : v)({chain}))'
    if isinstance(value, (int, float)):
        return f"Number({chain})"
    return f"({chain})"


def serialize_module_settings(
    module_settings: pydantic.BaseModel | Mapping[str, Any] | None,
    *,
    module_id: str | None = None,
) -> dict[str, Any] | None:
    """Converts validated ``moduleSettings`` into a plain JSON-serializable ``dict``.

    Returns ``None`` when ``module_settings`` is ``None``. Wrap the result in
    ``DataformVar(result, [])`` to emit it as a literal into ``includes/config.js``.
    """
    if module_settings is None:
        return None
    owner = f"module '{module_id}'" if module_id else "module"
    seen: set[int] = set()
    if isinstance(module_settings, pydantic.BaseModel):
        seen.add(id(module_settings))
        try:
            dumped = _dump_pydantic_model(
                module_settings,
                owner=owner,
                path="moduleSettings",
            )
            if isinstance(dumped, Mapping):
                return _mapping_to_json_compatible(
                    dumped,
                    owner=owner,
                    path="moduleSettings",
                    seen=seen,
                )
            raise CortexConfigError(
                f"Expected object payload from moduleSettings model "
                f"'{type(module_settings).__name__}' in {owner}, "
                f"got '{type(dumped).__name__}'."
            )
        finally:
            seen.discard(id(module_settings))
    if isinstance(module_settings, Mapping):
        return _mapping_to_json_compatible(
            module_settings,
            owner=owner,
            path="moduleSettings",
            seen=seen,
        )
    raise CortexConfigError(
        f"Unsupported moduleSettings type '{type(module_settings).__name__}' in {owner}; "
        "expected a Mapping or pydantic.BaseModel."
    )


def _dump_pydantic_model(
    model: pydantic.BaseModel,
    *,
    owner: str,
    path: str,
) -> Any:
    """Dumps a Pydantic model in ``python`` mode so normalization matches ``Mapping`` inputs."""
    try:
        return model.model_dump(by_alias=True, mode="python")
    except ValueError as exc:
        raise CortexConfigError(
            f"Failed to serialize moduleSettings model '{type(model).__name__}' "
            f"in {owner} at '{path}': {exc}"
        ) from exc


def _normalize_mapping_key(key: Any, *, owner: str, path: str) -> str:
    """Converts a ``moduleSettings`` mapping key to a JSON object property name."""
    raw = key
    while isinstance(raw, enum.Enum):
        raw = raw.value
    if isinstance(raw, str):
        return raw
    if raw is None or isinstance(raw, (bool, int)):
        return str(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise CortexConfigError(
                f"Non-finite float key {raw!r} in {owner} at '{path}'; "
                "moduleSettings mapping keys must be finite scalar values."
            )
        return str(raw)
    if isinstance(raw, decimal.Decimal):
        if not raw.is_finite():
            raise CortexConfigError(
                f"Non-finite Decimal key {raw!r} in {owner} at '{path}'; "
                "moduleSettings mapping keys must be finite scalar values."
            )
        return str(raw)
    if isinstance(raw, (datetime.datetime, datetime.date, datetime.time)):
        return raw.isoformat()
    if isinstance(raw, (pathlib.PurePath, uuid.UUID)):
        return str(raw)
    raise CortexConfigError(
        f"Unsupported moduleSettings mapping key type '{type(key).__name__}' "
        f"in {owner} at '{path}'; expected a string or scalar key."
    )


def _mapping_to_json_compatible(
    mapping: Mapping[Any, Any],
    *,
    owner: str,
    path: str,
    seen: set[int],
) -> dict[str, Any]:
    """Recursively converts a mapping into a strict JSON-compatible ``dict``."""
    obj_id = id(mapping)
    if obj_id in seen:
        raise CortexConfigError(
            f"Circular reference in {owner} at '{path}' while serializing moduleSettings."
        )
    seen.add(obj_id)
    try:
        result: dict[str, Any] = {}
        for k, v in mapping.items():
            key_str = _normalize_mapping_key(k, owner=owner, path=path)
            result[key_str] = _to_json_compatible(
                v,
                owner=owner,
                path=f"{path}.{key_str}",
                seen=seen,
            )
        return result
    finally:
        seen.discard(obj_id)


def _to_json_compatible(
    value: Any,
    *,
    owner: str = "module",
    path: str = "moduleSettings",
    seen: set[int] | None = None,
) -> Any:
    """Recursively normalizes module settings values into strict JSON-serializable primitives."""
    if seen is None:
        seen = set()
    if isinstance(value, enum.Enum):
        return _to_json_compatible(value.value, owner=owner, path=path, seen=seen)
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CortexConfigError(
                f"Non-finite float value {value!r} in {owner} at '{path}'; "
                "moduleSettings must contain only finite JSON values."
            )
        return value
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            raise CortexConfigError(
                f"Non-finite Decimal value {value!r} in {owner} at '{path}'; "
                "moduleSettings must contain only finite JSON values."
            )
        converted = float(value)
        if not math.isfinite(converted):
            raise CortexConfigError(
                f"Decimal value {value!r} overflows float in {owner} at '{path}'; "
                "moduleSettings must contain only finite JSON values."
            )
        return converted
    if isinstance(value, pydantic.BaseModel):
        obj_id = id(value)
        if obj_id in seen:
            raise CortexConfigError(
                f"Circular reference in {owner} at '{path}' while serializing moduleSettings."
            )
        seen.add(obj_id)
        try:
            dumped = _dump_pydantic_model(value, owner=owner, path=path)
            return _to_json_compatible(dumped, owner=owner, path=path, seen=seen)
        finally:
            seen.discard(obj_id)
    if isinstance(value, Mapping):
        return _mapping_to_json_compatible(value, owner=owner, path=path, seen=seen)
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in seen:
            raise CortexConfigError(
                f"Circular reference in {owner} at '{path}' while serializing moduleSettings."
            )
        seen.add(obj_id)
        try:
            return [
                _to_json_compatible(v, owner=owner, path=f"{path}[{i}]", seen=seen)
                for i, v in enumerate(value)
            ]
        finally:
            seen.discard(obj_id)
    if isinstance(value, (set, frozenset)):
        return [
            _to_json_compatible(v, owner=owner, path=f"{path}[{i}]", seen=seen)
            for i, v in enumerate(
                sorted(value, key=lambda item: (type(item).__qualname__, str(item)))
            )
        ]
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (pathlib.PurePath, uuid.UUID)):
        return str(value)
    raise CortexConfigError(
        f"Unsupported moduleSettings value of type '{type(value).__name__}' in {owner} "
        f"at '{path}'; expected JSON-serializable primitives, mappings, sequences, "
        "dates/times, finite Decimals, Paths, UUIDs, Enums, or Pydantic models."
    )
