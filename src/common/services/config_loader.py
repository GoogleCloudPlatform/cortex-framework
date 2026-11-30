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

"""Configuration loader and syntactic/semantic validation orchestrator."""

from __future__ import annotations

import pathlib
import types
from typing import Annotated, Any, Union, get_args, get_origin

import pydantic
import yaml

from common.schemas.config_schema import GlobalConfig
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.builder_resolver import PluginOverrides
from common.services.catalog_service import CatalogService
from common.services.config_preprocessor import ConfigPreprocessor
from common.services.config_validator import ConfigValidator
from common.services.module_catalog import ModuleCatalog
from common.services.workspace_resolver import WorkspaceResolver

_DISCRIMINATOR_TAGS = frozenset(
    {
        "dataform",
        "git",
        "lakehouse_delta_share",
        "analytics_hub",
    }
)


def format_parent_path(error_path: tuple[Any, ...]) -> str:
    """Formats a validation error path tuple into a human-readable YAML configuration path."""
    if not error_path:
        return "root"
    parts: list[str] = []
    for x in error_path:
        if isinstance(x, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{x}]"
        elif (
            x in _DISCRIMINATOR_TAGS
            and parts
            and (parts[-1].endswith("]") or parts[-1] == "target")
        ):
            continue
        else:
            parts.append(str(x))
    return " -> ".join(parts)


def _extract_models(annotation: Any) -> list[type[pydantic.BaseModel]]:
    """Unwraps annotations (Annotated, Union, list, dict) to discover Pydantic models."""
    if annotation is None:
        return []
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is Annotated:
        return _extract_models(args[0])

    if origin in (Union, types.UnionType):
        models: list[type[pydantic.BaseModel]] = []
        for arg in args:
            models.extend(_extract_models(arg))
        return models

    if origin is list:
        return _extract_models(args[0])

    if origin is dict:
        return _extract_models(args[1]) if len(args) > 1 else []

    if isinstance(annotation, type) and issubclass(annotation, pydantic.BaseModel):
        return [annotation]

    return []


def find_models_for_error_path(
    model_class: type[pydantic.BaseModel], error_path: tuple[Any, ...]
) -> list[type[pydantic.BaseModel]]:
    """Traverses the Pydantic schema along an error path to locate target model classes."""
    current_models = [model_class]
    for part in error_path:
        if isinstance(part, int) or part in _DISCRIMINATOR_TAGS:
            continue
        next_models: list[type[pydantic.BaseModel]] = []
        for m in current_models:
            for field_name, field_info in m.model_fields.items():
                if (field_info.alias or field_name) == part or field_name == part:
                    next_models.extend(_extract_models(field_info.annotation))
        current_models = next_models
        if not current_models:
            break
    return current_models


def build_known_keys_map(
    model_class: type[pydantic.BaseModel],
    path: list[str] | None = None,
    result_map: dict[str, set[str]] | None = None,
) -> dict[str, str]:
    """Recursively constructs a global mapping of field aliases to their expected parent path."""
    if path is None:
        path = []
    if result_map is None:
        result_map = {}

    parent_str = " -> ".join(path) or "root"
    for field_name, field_info in model_class.model_fields.items():
        alias = field_info.alias or field_name
        result_map.setdefault(alias, set()).add(parent_str)

        sub_models = _extract_models(field_info.annotation)
        for sub_model in sub_models:
            build_known_keys_map(sub_model, path + [alias], result_map)

    return {k: " OR ".join(sorted(v)) for k, v in result_map.items()}


_KNOWN_KEYS_PARENT_MAP = build_known_keys_map(GlobalConfig)


def snake_to_camel(name: str) -> str:
    """Converts a snake_case string to camelCase."""
    parts = name.split("_")
    return parts[0] + "".join(word.capitalize() for word in parts[1:])


def _format_pydantic_errors(exc: pydantic.ValidationError) -> list[str]:
    """Formats Pydantic schema validation errors into developer-friendly messages."""
    errors: list[str] = []
    for error in exc.errors():
        error_path = error["loc"]
        raw_msg = error["msg"]
        msg = raw_msg[len("Value error, ") :] if raw_msg.startswith("Value error, ") else raw_msg
        error_type = error["type"]
        sub_msgs = msg.split("\n")

        for sub_msg in sub_msgs:
            if error_type == "missing":
                field_name_str = str(error_path[-1])
                parent_path = format_parent_path(error_path[:-1])
                errors.append(f"Missing required field '{field_name_str}' under '{parent_path}'.")
            elif error_type == "extra_forbidden":
                key = str(error_path[-1])
                parent_path = format_parent_path(error_path[:-1])

                parent_models = find_models_for_error_path(GlobalConfig, error_path[:-1])
                casing_alias = None
                for m in parent_models:
                    for f_name, f_info in m.model_fields.items():
                        alias = f_info.alias or f_name
                        if f_name == key and alias != key:
                            casing_alias = alias
                            break
                    if casing_alias:
                        break

                if casing_alias:
                    errors.append(
                        f"Invalid key casing: '{key}' under '{parent_path}'. "
                        f"Please use camelCase format: '{casing_alias}'."
                    )
                else:
                    camel_key = snake_to_camel(key)
                    suggested_parent = _KNOWN_KEYS_PARENT_MAP.get(key) or (
                        _KNOWN_KEYS_PARENT_MAP.get(camel_key)
                    )
                    if suggested_parent:
                        errors.append(
                            f"Unexpected field '{key}' under '{parent_path}'. "
                            "This field is likely incorrectly indented. "
                            f"Did you mean to place it under '{suggested_parent}'?"
                        )
                    else:
                        errors.append(
                            f"Unknown or unexpected field '{key}' found under '{parent_path}'."
                        )
            else:
                if len(sub_msgs) > 1:
                    errors.append(sub_msg)
                else:
                    loc_path = " -> ".join(str(x) for x in error_path)
                    inp = error.get("input")
                    errors.append(
                        f"Schema validation failed at '{loc_path}': "
                        f"{sub_msg}. Provided value: {inp}."
                    )
    return errors


class ConfigLoader:
    """Configuration loader producing syntactic ``GlobalConfig`` AST or ``ResolvedWorkspace``."""

    @classmethod
    def load(
        cls,
        config_filepath: pathlib.Path,
    ) -> tuple[GlobalConfig | None, list[str]]:
        """Loads, preprocesses, and validates ``config.yaml`` into a pure syntactic AST."""
        raw_dict, read_errors = cls._read_yaml_file(config_filepath)
        if read_errors:
            return None, read_errors
        return cls.load_dict(raw_dict, config_dir=config_filepath.parent)

    @classmethod
    def load_dict(
        cls,
        raw_dict: dict[str, Any] | None,
        config_dir: pathlib.Path | None = None,
    ) -> tuple[GlobalConfig | None, list[str]]:
        """Preprocesses and validates a raw dictionary into a pure syntactic ``GlobalConfig``."""
        del config_dir

        if not raw_dict:
            return None, ["Config dictionary is empty."]

        if not isinstance(raw_dict, dict):
            return None, ["Config must be a dictionary."]

        try:
            processed_dict = ConfigPreprocessor().process(raw_dict)
        except Exception as exc:  # noqa: BLE001
            return None, [f"Failed to preprocess configuration: {exc}"]

        try:
            global_config = GlobalConfig.model_validate(processed_dict)
        except pydantic.ValidationError as exc:
            return None, _format_pydantic_errors(exc)

        return global_config, []

    @classmethod
    def load_and_resolve(
        cls,
        config_filepath: pathlib.Path,
        *,
        workspace_root: pathlib.Path | None = None,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        catalog_service: CatalogService | None = None,
        check_online_catalogs: bool = False,
    ) -> tuple[ResolvedWorkspace | None, list[str]]:
        """Loads ``config.yaml``, resolves ``ResolvedWorkspace``, and validates DAG contracts."""
        raw_dict, read_errors = cls._read_yaml_file(config_filepath)
        if read_errors:
            return None, read_errors
        return cls.load_and_resolve_dict(
            raw_dict,
            config_dir=config_filepath.parent,
            workspace_root=workspace_root,
            plugins=plugins,
            module_catalog=module_catalog,
            catalog_service=catalog_service,
            check_online_catalogs=check_online_catalogs,
        )

    @classmethod
    def load_and_resolve_dict(
        cls,
        raw_dict: dict[str, Any] | None,
        config_dir: pathlib.Path | None = None,
        *,
        workspace_root: pathlib.Path | None = None,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        catalog_service: CatalogService | None = None,
        check_online_catalogs: bool = False,
    ) -> tuple[ResolvedWorkspace | None, list[str]]:
        """Loads a raw dict, resolves ``ResolvedWorkspace``, and validates DAG contracts."""
        eff_config_dir = (config_dir or pathlib.Path.cwd()).resolve()
        global_config, syntax_errors = cls.load_dict(raw_dict, config_dir=eff_config_dir)
        if global_config is None or syntax_errors:
            return None, syntax_errors

        workspace, _, _ = WorkspaceResolver.resolve_with_context(
            global_config,
            config_dir=eff_config_dir,
            workspace_root=workspace_root,
            plugins=plugins,
            module_catalog=module_catalog,
        )
        eff_catalog_service = catalog_service
        if eff_catalog_service is None and check_online_catalogs and workspace.catalogs:
            eff_catalog_service = CatalogService(workspace.catalogs)

        validation_errors = ConfigValidator.validate(
            workspace,
            catalog_service=eff_catalog_service,
        )
        return (workspace if not validation_errors else None), validation_errors

    @classmethod
    def load_and_validate(
        cls,
        config_filepath: pathlib.Path,
        *,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        catalog_service: CatalogService | None = None,
        check_online_catalogs: bool = False,
    ) -> tuple[GlobalConfig | None, list[str]]:
        """Loads, resolves, and validates ``config.yaml``, returning ``(GlobalConfig, errors)``."""
        workspace, errors = cls.load_and_resolve(
            config_filepath,
            plugins=plugins,
            module_catalog=module_catalog,
            catalog_service=catalog_service,
            check_online_catalogs=check_online_catalogs,
        )
        return (workspace.global_config if workspace is not None else None), errors

    @classmethod
    def load_and_validate_dict(
        cls,
        raw_dict: dict[str, Any] | None,
        config_dir: pathlib.Path | None = None,
        *,
        workspace_root: pathlib.Path | None = None,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        catalog_service: CatalogService | None = None,
        check_online_catalogs: bool = False,
    ) -> tuple[GlobalConfig | None, list[str]]:
        """Loads, resolves, and validates a raw dict, returning ``(GlobalConfig, errors)``."""
        workspace, errors = cls.load_and_resolve_dict(
            raw_dict,
            config_dir=config_dir,
            workspace_root=workspace_root,
            plugins=plugins,
            module_catalog=module_catalog,
            catalog_service=catalog_service,
            check_online_catalogs=check_online_catalogs,
        )
        return (workspace.global_config if workspace is not None else None), errors

    @staticmethod
    def _read_yaml_file(
        config_filepath: pathlib.Path,
    ) -> tuple[dict[str, Any] | None, list[str]]:
        try:
            with open(config_filepath, encoding="utf-8") as f:
                raw_dict = yaml.safe_load(f)
        except yaml.YAMLError as exc:
            return None, [
                f"YAML syntax error in '{config_filepath}': {exc}\n"
                "Please check that the file format is valid YAML."
            ]
        except FileNotFoundError:
            return None, [f"Config file not found at '{config_filepath}'."]
        except Exception as exc:  # noqa: BLE001
            return None, [f"Unexpected error loading config file: {exc}"]
        return raw_dict, []
