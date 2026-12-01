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

"""Dataform CLI compilation service for compiling generated workspaces into SQL graphs."""

import json
import logging
import pathlib
import shutil
import subprocess
from typing import Any

from pydantic import BaseModel, Field

from common.errors import CortexBuildError

logger = logging.getLogger(__name__)


class DataformTarget(BaseModel):
    """Represents a BigQuery target database/schema/table in Dataform."""

    database: str = ""
    schema_name: str = Field(default="", alias="schema")
    name: str = ""

    model_config = {"populate_by_name": True}


class DataformColumnDescriptor(BaseModel):
    """Represents documented column metadata in Dataform actionDescriptor."""

    path: list[str] = Field(default_factory=list)
    description: str = ""
    bigquery_policy_tags: list[str] = Field(default_factory=list, alias="bigqueryPolicyTags")

    model_config = {"populate_by_name": True}

    @property
    def column_name(self) -> str:
        """Returns the full dotted column path (for example ``address.city`` or ``id``)."""
        return ".".join(self.path)


class DataformActionDescriptor(BaseModel):
    """Represents documentation descriptor attached to a Dataform action."""

    description: str = ""
    columns: list[DataformColumnDescriptor] = Field(default_factory=list)


class DataformTableAction(BaseModel):
    """Represents a compiled table, view, or incremental model in Dataform."""

    name: str = ""
    target: DataformTarget = Field(default_factory=DataformTarget)
    type: str = "table"
    has_output: bool = False
    query: str = ""
    file_name: str = Field(default="", alias="fileName")
    dependency_targets: list[DataformTarget] = Field(
        default_factory=list, alias="dependencyTargets"
    )
    action_descriptor: DataformActionDescriptor = Field(
        default_factory=DataformActionDescriptor, alias="actionDescriptor"
    )
    tags: list[str] = Field(default_factory=list)
    unique_key: list[str] = Field(default_factory=list, alias="uniqueKey")
    bigquery: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @property
    def display_name(self) -> str:
        """Returns the canonical model name."""
        return (
            self.name
            or self.target.name
            or (pathlib.Path(self.file_name).stem if self.file_name else "")
        )


class DataformOperationAction(BaseModel):
    """Represents a custom SQL operation action in Dataform."""

    target: DataformTarget | None = None
    has_output: bool = Field(default=False, alias="hasOutput")
    queries: list[str] = Field(default_factory=list)
    file_name: str = Field(default="", alias="fileName")
    dependency_targets: list[DataformTarget] = Field(
        default_factory=list, alias="dependencyTargets"
    )
    action_descriptor: DataformActionDescriptor = Field(
        default_factory=DataformActionDescriptor, alias="actionDescriptor"
    )
    tags: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}

    def to_table_action(self) -> DataformTableAction:
        """Converts an operation action into a normalized DataformTableAction."""
        name = (
            self.target.name
            if self.target and self.target.name
            else pathlib.Path(self.file_name).stem
        )
        target = self.target or DataformTarget(name=name)
        return DataformTableAction(
            name=name,
            target=target,
            type="operation",
            has_output=self.has_output,
            query="\n\n".join(self.queries),
            fileName=self.file_name,
            dependencyTargets=self.dependency_targets,
            actionDescriptor=self.action_descriptor,
            tags=self.tags,
        )


class DataformDeclarationAction(BaseModel):
    """Represents a declared raw source table in Dataform."""

    target: DataformTarget = Field(default_factory=DataformTarget)

    model_config = {"populate_by_name": True}


class DataformCompilationGraph(BaseModel):
    """Structured representation of the full Dataform compilation graph."""

    project_config: dict[str, Any] = Field(default_factory=dict, alias="projectConfig")
    tables: list[DataformTableAction] = Field(default_factory=list)
    operations: list[DataformOperationAction] = Field(default_factory=list)
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    declarations: list[DataformDeclarationAction] = Field(default_factory=list)
    compilation_errors: list[dict[str, Any]] = Field(
        default_factory=list, alias="compilationErrors"
    )

    model_config = {"populate_by_name": True}

    def get_all_actions(self) -> list[DataformTableAction]:
        """Returns combined list of tables and operations as normalized table actions."""
        combined = list(self.tables)
        for op in self.operations:
            combined.append(op.to_table_action())
        return combined


class DataformCompiler:
    """Service that discovers Dataform CLI, compiles Dataform projects, and parses output."""

    DEFAULT_COMPILE_TIMEOUT = "5m"

    @classmethod
    def find_compiler_command(cls, workspace_dir: pathlib.Path) -> list[str]:
        """Detects the available Dataform CLI command.

        Returns:
            Command list (e.g. ['dataform', 'compile', '<dir>', '--json', '--timeout=5m']
            or npx fallback).

        Raises:
            CortexBuildError: If neither 'dataform' nor 'npx' is found.
        """
        abs_workspace = str(workspace_dir.resolve())
        timeout_flag = f"--timeout={cls.DEFAULT_COMPILE_TIMEOUT}"
        if shutil.which("dataform"):
            return ["dataform", "compile", abs_workspace, "--json", timeout_flag]

        if shutil.which("npx"):
            logger.info(
                "'dataform' binary not found. Using 'npx -y @dataform/cli@latest' fallback."
            )
            return [
                "npx",
                "-y",
                "@dataform/cli@latest",
                "compile",
                abs_workspace,
                "--json",
                timeout_flag,
            ]

        raise CortexBuildError(
            "Dataform CLI is not installed or not found in system PATH.",
            hint=(
                "Please install Dataform CLI globally via npm:\n"
                "  npm install -g @dataform/cli\n"
                "or ensure Node.js and npx are installed on your machine."
            ),
        )

    @classmethod
    def compile(cls, workspace_dir: pathlib.Path) -> DataformCompilationGraph:
        """Executes Dataform compilation on the given workspace directory.

        Args:
            workspace_dir: Path to the generated Dataform project workspace.

        Returns:
            Parsed DataformCompilationGraph model.

        Raises:
            CortexBuildError: On compilation errors or invalid JSON output.
        """
        if not workspace_dir.is_dir():
            raise CortexBuildError(
                f"Dataform workspace directory not found: {workspace_dir}",
                hint=(
                    "Verify that the build output directory exists and "
                    "contains workflow_settings.yaml."
                ),
            )

        import time

        cmd = cls.find_compiler_command(workspace_dir)
        compiler_name = cmd[0] if cmd[0] != "npx" else "npx @dataform/cli"
        logger.info(
            "Compiling Dataform project at %s via %s (command: %s)...",
            workspace_dir,
            compiler_name,
            " ".join(cmd),
        )

        start_time = time.time()
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                cwd=str(workspace_dir),
            )
        except Exception as e:
            raise CortexBuildError(
                f"Failed to execute Dataform compiler command: {e}",
                hint="Verify that Node.js / Dataform CLI has proper execution permissions.",
            ) from e

        elapsed = time.time() - start_time
        logger.info(
            "Dataform CLI execution completed in %.2f seconds (exit code: %d).",
            elapsed,
            result.returncode,
        )

        if result.returncode != 0:
            error_output = (result.stderr or result.stdout).strip()
            if "npm error 403" in error_output:
                logger.warning(
                    "NPM 403 detected during compilation. "
                    "Attempting to refresh Google Artifact Registry auth..."
                )
                try:
                    subprocess.run(
                        [
                            "npx",
                            "--yes",
                            "--registry=https://registry.npmjs.org/",
                            "google-artifactregistry-auth",
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    # Retry compilation after auth refresh
                    result = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        check=False,
                        cwd=str(workspace_dir),
                    )
                    if result.returncode == 0:
                        data = json.loads(result.stdout)
                        ast_file = workspace_dir / "compilation_graph.json"
                        try:
                            ast_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
                            logger.debug("Saved Dataform compilation graph to %s", ast_file)
                        except Exception as save_err:
                            logger.warning(
                                "Could not save compilation graph JSON to %s: %s",
                                ast_file,
                                save_err,
                            )
                        return DataformCompilationGraph.model_validate(data)
                    error_output = (result.stderr or result.stdout).strip()
                except Exception:
                    pass

                raise CortexBuildError(
                    f"Dataform compilation failed (NPM 403 Forbidden):\n{error_output}",
                    hint=(
                        "Your NPM / Google Artifact Registry credentials may be expired.\n"
                        "Try running: npx google-artifactregistry-auth "
                        "(or refresh your NPM registry credentials)."
                    ),
                )

            raise CortexBuildError(
                f"Dataform compilation failed:\n{error_output}",
                hint=(
                    "Check your SQLX definitions and includes/config.js for syntax errors "
                    "or missing dependencies."
                ),
            )

        try:
            data = json.loads(result.stdout)
            ast_file = workspace_dir / "compilation_graph.json"
            try:
                ast_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
                logger.debug("Saved Dataform compilation graph to %s", ast_file)
            except Exception as save_err:
                logger.warning(
                    "Could not save compilation graph JSON to %s: %s", ast_file, save_err
                )
            return DataformCompilationGraph.model_validate(data)
        except json.JSONDecodeError as e:
            snippet = result.stdout[:500]
            raise CortexBuildError(
                f"Failed to parse Dataform compiler JSON output: {e}\nOutput was: {snippet}",
                hint="Ensure Dataform CLI outputted valid JSON when called with --json.",
            ) from e
