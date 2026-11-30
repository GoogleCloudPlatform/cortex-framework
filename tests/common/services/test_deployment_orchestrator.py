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

"""Unit tests for DeploymentOrchestrator and partition drift detection."""

from __future__ import annotations

import pathlib
import types
from collections.abc import Callable, Sequence
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest
import yaml

from common.deployers.base import Deployer
from common.deployers.dataform.deployer import DataformDeployer
from common.errors import CortexDeployError, CortexGcpError
from common.schemas.config_schema import (
    DataformDeploymentTargetConfig,
    DeploymentTargetConfig,
    GlobalConfig,
)
from common.schemas.table_settings_schema import PartitionDetails
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.partition_drift import _has_partition_drift, warn_partition_drift
from common.services.workspace_resolver import WorkspaceResolver


def test_warn_partition_drift_detects_mismatches_and_skips_views_and_missing_tables(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "drift_ns"
    mod_dir = ns_root / "products" / "fin_ops"
    mod_dir.mkdir(parents=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "drift_ns", "path": str(ns_root)}],
                "datasets": [{"id": "prod_ds", "projectId": "proj-a", "datasetId": "fin_ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "fin_prod",
                            "modulePath": "drift_ns.products.fin_ops",
                            "dataTargetId": "prod_ds",
                            "inlineTableSettings": {
                                "tbl_matching_day": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "partitionDetails": {
                                        "column": "order_date",
                                        "partitionType": "time",
                                        "dataType": "DATE",
                                        "timeGrain": "day",
                                    },
                                },
                                "tbl_grain_drift": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "partitionDetails": {
                                        "column": "order_date",
                                        "partitionType": "time",
                                        "dataType": "DATE",
                                        "timeGrain": "day",
                                    },
                                },
                                "tbl_int_drift": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "partitionDetails": {
                                        "column": "fiscal_year",
                                        "partitionType": "integer",
                                        "rangeStart": 2000,
                                        "rangeEnd": 2050,
                                        "rangeInterval": 1,
                                    },
                                },
                                "tbl_view_skipped": {
                                    "enabled": True,
                                    "materializationType": "view",
                                },
                                "tbl_not_yet_created": {
                                    "enabled": True,
                                    "materializationType": "table",
                                },
                                "tbl_deprecated_time_unpartitioned": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "partitionDetails": {
                                        "column": "bq_loaded_at",
                                        "partitionType": "time",
                                        "timeGrain": "day",
                                    },
                                },
                            },
                        }
                    ]
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors, f"Unexpected resolution errors: {ws.resolution_errors}"

    live_tables = {
        "proj-a.fin_ds.tbl_matching_day": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=types.SimpleNamespace(field="order_date", type_="DAY"),
            range_partitioning=None,
        ),
        "proj-a.fin_ds.tbl_grain_drift": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=types.SimpleNamespace(field="order_date", type_="MONTH"),
            range_partitioning=None,
        ),
        "proj-a.fin_ds.tbl_int_drift": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=None,
            range_partitioning=types.SimpleNamespace(
                field="fiscal_year",
                range_=types.SimpleNamespace(start=2000, end=2050, interval=10),
            ),
        ),
        "proj-a.fin_ds.tbl_deprecated_time_unpartitioned": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=None,
            range_partitioning=None,
        ),
    }

    mock_client = MagicMock()
    mock_client.list_tables.return_value = [
        types.SimpleNamespace(table_id="tbl_matching_day"),
        types.SimpleNamespace(table_id="tbl_grain_drift"),
        types.SimpleNamespace(table_id="tbl_int_drift"),
        types.SimpleNamespace(table_id="tbl_deprecated_time_unpartitioned"),
    ]
    mock_client.get_table.side_effect = lambda fqn: live_tables[fqn]

    mock_bq_mgr = MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    warnings = warn_partition_drift(ws, bq_manager=mock_bq_mgr)
    assert len(warnings) == 2
    assert any("tbl_grain_drift" in w and "TIME(order_date, MONTH)" in w for w in warnings)
    assert any("tbl_int_drift" in w and "step 10" in w for w in warnings)
    assert all("tbl_matching_day" not in w for w in warnings)
    assert all("tbl_deprecated_time_unpartitioned" not in w for w in warnings)


@pytest.mark.parametrize(
    ("time_grain", "live_grain", "expected_drift"),
    [
        # An omitted or empty time grain is DAY, as in the partition expression.
        (None, "DAY", False),
        (None, "MONTH", True),
        ("", "DAY", False),
        ("", "MONTH", True),
        ("day", "DAY", False),
        ("month", "DAY", True),
        ("MONTH", "MONTH", False),
    ],
)
def test_has_partition_drift_compares_the_effective_time_grain(
    time_grain: str | None, live_grain: str, expected_drift: bool
) -> None:
    configured = PartitionDetails.model_validate(
        {"column": "c", "partitionType": "time", "dataType": "DATE", "timeGrain": time_grain}
    )
    live_table = types.SimpleNamespace(
        time_partitioning=types.SimpleNamespace(field="c", type_=live_grain),
        range_partitioning=None,
    )
    assert _has_partition_drift(live_table, configured) is expected_drift


def test_warn_partition_drift_honors_builder_default_materialization_type_view(
    tmp_path: pathlib.Path,
) -> None:
    from typing import ClassVar

    from common.schemas.enums import MaterializationType
    from common.sdk import FlatProductBuilder, PluginOverrides

    class _ViewDefaultBuilder(FlatProductBuilder):
        default_materialization_type: ClassVar[MaterializationType | None] = (
            MaterializationType.VIEW
        )

    ns_root = tmp_path / "view_ns"
    mod_dir = ns_root / "products" / "v_prod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "view_default_plugin"}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "view_ns", "path": str(ns_root)}],
                "datasets": [{"id": "prod_ds", "projectId": "proj-v", "datasetId": "ds_v"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "vp",
                            "modulePath": "view_ns.products.v_prod",
                            "dataTargetId": "prod_ds",
                            "inlineTableSettings": {
                                "implicit_view": {"enabled": True},
                                "explicit_table": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "partitionDetails": {
                                        "column": "dt",
                                        "partitionType": "time",
                                        "dataType": "DATE",
                                        "timeGrain": "day",
                                    },
                                },
                            },
                        }
                    ]
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(builders={"view_default_plugin": _ViewDefaultBuilder}),
    )
    assert not ws.resolution_errors

    live_tables = {
        "proj-v.ds_v.implicit_view": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=types.SimpleNamespace(field="dt", type_="DAY"),
            range_partitioning=None,
        ),
        "proj-v.ds_v.explicit_table": types.SimpleNamespace(
            table_type="TABLE",
            time_partitioning=types.SimpleNamespace(field="dt", type_="MONTH"),
            range_partitioning=None,
        ),
    }
    mock_client = MagicMock()
    mock_client.list_tables.return_value = [
        types.SimpleNamespace(table_id="implicit_view"),
        types.SimpleNamespace(table_id="explicit_table"),
    ]
    mock_client.get_table.side_effect = lambda fqn: live_tables[fqn]
    mock_bq_mgr = MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    warnings = warn_partition_drift(ws, bq_manager=mock_bq_mgr)
    assert len(warnings) == 1
    assert "explicit_table" in warnings[0]
    assert all("implicit_view" not in w for w in warnings)


def test_orchestrator_two_dataform_targets_share_checks_and_reuse_deployers(
    tmp_path: pathlib.Path,
) -> None:
    """Two Dataform targets check each repo project once, share checks, and reuse clients."""
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {
                "targets": [
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df-1",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo-1",
                            "workspaceName": "ws-1",
                        },
                    },
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df-2",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo-2",
                            "workspaceName": "ws-2",
                        },
                    },
                ]
            },
        }
    )
    ws = MagicMock()
    ws.global_config = cfg
    ws.foundations = []
    ws.products = []

    with (
        patch("common.deployers.dataform.deployer.DataformClient") as mock_df_client_cls,
        patch("common.deployers.dataform.deployer.DataformWorkspaceProvisioner") as mock_prov_cls,
        patch("common.deployers.dataform.deployer.DataformWorkspaceReconciler") as mock_rec_cls,
        patch("common.deployers.dataform.deployer.warn_partition_drift") as mock_drift,
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager") as mock_bq_cls,
        patch("common.services.telemetry.telemetry_logger.EventLogger") as mock_telemetry,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="y") as mock_input,
    ):
        mock_prov_cls.return_value.provision_workspace.return_value = True
        mock_rec_cls.return_value.reconcile_workspace.return_value = True
        mock_telemetry.for_dataform_repository.return_value = None
        mock_su_cls.return_value.is_api_enabled.return_value = True

        # ds_tgt is missing during validate_datasets, then exists; dataform_assertions exists.
        ds_tgt_lookup_count = 0

        def get_dataset_side_effect(proj: str, ds: str) -> object | None:
            nonlocal ds_tgt_lookup_count
            if (proj, ds) == ("proj-tgt", "ds_tgt"):
                ds_tgt_lookup_count += 1
                return None if ds_tgt_lookup_count == 1 else MagicMock(location="US")
            return MagicMock(location="US")

        mock_bq_cls.return_value.get_dataset.side_effect = get_dataset_side_effect
        mock_bq_cls.return_value.create_dataset.return_value = True
        mock_bq_cls.return_value.is_dataset_in_location.return_value = True

        orchestrator = DeploymentOrchestrator(workspace=ws, output_dir=dist_dir)
        orchestrator.preflight_deployments()
        assert orchestrator.execute_deployments() is True

        # One pass: bigquery once on proj-tgt, dataform.googleapis.com once per repo project
        assert mock_su_cls.return_value.is_api_enabled.call_args_list == [
            call("proj-tgt", "bigquery.googleapis.com"),
            call("proj-df-1", "dataform.googleapis.com"),
            call("proj-df-2", "dataform.googleapis.com"),
        ]
        # Each target dataset looked up once in validate_datasets and validate_dataset_location
        assert mock_bq_cls.return_value.get_dataset.call_count == 4
        # Missing dataset prompts once and creates once
        mock_input.assert_called_once()
        mock_bq_cls.return_value.create_dataset.assert_called_once_with(
            "proj-tgt", "ds_tgt", location="US"
        )
        # Partition drift check runs once
        mock_drift.assert_called_once_with(ws)
        # One DataformDeployer, and so one DataformClient, serves both targets and both phases
        assert mock_df_client_cls.call_count == 1


def test_orchestrator_dataform_and_git_target_runs_gcp_checks_only_for_dataform(
    tmp_path: pathlib.Path,
) -> None:
    """With Dataform and Git targets, the Git target adds no GCP calls and drift runs once."""
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {
                "targets": [
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo",
                            "workspaceName": "ws",
                        },
                    },
                    {
                        "type": "git",
                        "enabled": True,
                        "targetSettings": {"repositoryUrl": "https://example.com/repo.git"},
                    },
                ]
            },
        }
    )
    ws = MagicMock()
    ws.global_config = cfg

    with (
        patch("common.deployers.dataform.deployer.DataformClient"),
        patch("common.deployers.dataform.deployer.warn_partition_drift") as mock_drift,
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager") as mock_bq_cls,
    ):
        mock_su_cls.return_value.is_api_enabled.return_value = True
        mock_bq_cls.return_value.get_dataset.return_value = MagicMock(location="US")
        mock_bq_cls.return_value.is_dataset_in_location.return_value = True

        orchestrator = DeploymentOrchestrator(workspace=ws, output_dir=tmp_path / "dist")
        orchestrator.preflight_deployments()

        assert mock_su_cls.return_value.is_api_enabled.call_args_list == [
            call("proj-tgt", "bigquery.googleapis.com"),
            call("proj-df", "dataform.googleapis.com"),
        ]
        mock_drift.assert_called_once_with(ws)


def test_orchestrator_git_only_target_skips_partition_drift_and_gcp_calls(
    tmp_path: pathlib.Path,
) -> None:
    """With only a Git target, neither GCP checks nor partition drift run."""
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {
                "targets": [
                    {
                        "type": "git",
                        "enabled": True,
                        "targetSettings": {"repositoryUrl": "https://example.com/repo.git"},
                    }
                ]
            },
        }
    )
    ws = MagicMock()
    ws.global_config = cfg

    with (
        patch("common.deployers.dataform.deployer.warn_partition_drift") as mock_drift,
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager") as mock_bq_cls,
    ):
        orchestrator = DeploymentOrchestrator(workspace=ws, output_dir=tmp_path / "dist")
        orchestrator.preflight_deployments()

        mock_su_cls.assert_not_called()
        mock_bq_cls.assert_not_called()
        mock_drift.assert_not_called()


_GIT_TARGET: dict[str, Any] = {
    "type": "git",
    "enabled": True,
    "targetSettings": {"repositoryUrl": "https://example.com/repo.git"},
}


def _dataform_target(repo: str, *, enabled: bool = True) -> dict[str, Any]:
    return {
        "type": "dataform",
        "enabled": enabled,
        "targetSettings": {
            "repositoryProjectId": "proj-df",
            "repositoryRegion": "us-central1",
            "repositoryName": repo,
            "workspaceName": "ws",
        },
    }


def _workspace(targets: list[dict[str, Any]]) -> MagicMock:
    """Builds a workspace with one foundation (proj-src to proj-tgt) and the given targets."""
    ws = MagicMock()
    ws.global_config = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {"targets": targets},
        }
    )
    return ws


class _RecordingDeployer(Deployer):
    """Deployer stand-in that records the targets of each preflight call."""

    def __init__(self) -> None:
        super().__init__()
        self.preflight_calls: list[list[DeploymentTargetConfig]] = []

    def preflight(self, workspace: Any, targets: Sequence[DeploymentTargetConfig]) -> None:
        self.preflight_calls.append(list(targets))

    def deploy(self, global_config: Any, target: Any, output_dir: pathlib.Path) -> bool:
        return True


def test_orchestrator_preflights_each_deployer_once_with_all_its_enabled_targets(
    tmp_path: pathlib.Path,
) -> None:
    built: list[str] = []
    created: dict[str, _RecordingDeployer] = {}

    def factory_for(target_type: str) -> Callable[[], Deployer]:
        def build() -> Deployer:
            built.append(target_type)
            created[target_type] = _RecordingDeployer()
            return created[target_type]

        return build

    orchestrator = DeploymentOrchestrator(
        workspace=_workspace(
            [
                _dataform_target("repo-1"),
                _GIT_TARGET,
                _dataform_target("repo-2"),
                _dataform_target("repo-3", enabled=False),
            ]
        ),
        output_dir=tmp_path,
        deployer_factories={"dataform": factory_for("dataform"), "git": factory_for("git")},
    )

    orchestrator.preflight_deployments()

    assert sorted(built) == ["dataform", "git"]
    [dataform_targets] = created["dataform"].preflight_calls
    assert [
        t.target_settings.repository_name
        for t in dataform_targets
        if isinstance(t, DataformDeploymentTargetConfig)
    ] == ["repo-1", "repo-2"]
    [git_targets] = created["git"].preflight_calls
    assert len(git_targets) == 1


def test_orchestrator_builds_a_deployer_only_for_enabled_target_types(
    tmp_path: pathlib.Path,
) -> None:
    built: list[str] = []

    def factory_for(target_type: str) -> Callable[[], Deployer]:
        def build() -> Deployer:
            built.append(target_type)
            return _RecordingDeployer()

        return build

    orchestrator = DeploymentOrchestrator(
        workspace=_workspace([_GIT_TARGET, _dataform_target("repo", enabled=False)]),
        output_dir=tmp_path,
        deployer_factories={"dataform": factory_for("dataform"), "git": factory_for("git")},
    )

    orchestrator.preflight_deployments()

    # No Dataform deployer is built for a disabled target.
    assert built == ["git"]


def test_orchestrator_uses_the_built_in_deployer_for_a_type_without_a_factory(
    tmp_path: pathlib.Path,
) -> None:
    ws = _workspace([_dataform_target("repo"), _GIT_TARGET])
    git_deployer = _RecordingDeployer()
    with (
        patch("common.deployers.dataform.deployer.DataformClient"),
        patch("common.deployers.dataform.deployer.warn_partition_drift"),
        patch("common.deployers.dataform.deployer.GcpEnvironmentChecker") as mock_checker_cls,
    ):
        orchestrator = DeploymentOrchestrator(
            workspace=ws,
            output_dir=tmp_path,
            deployer_factories={"git": lambda: git_deployer},
        )
        orchestrator.preflight_deployments()

    # The Git target went to the supplied deployer and the Dataform target to the built-in
    # one, which builds a checker without provisioning flags.
    assert len(git_deployer.preflight_calls) == 1
    mock_checker_cls.assert_called_once_with(ws.global_config, workspace=ws)
    mock_checker_cls.return_value.validate_deployment_targets.assert_called_once_with(
        additional_apis={"proj-df": {"dataform.googleapis.com"}}
    )


def test_dataform_deployer_reuses_injected_env_checker() -> None:
    ws = _workspace([_dataform_target("repo")])
    checker = MagicMock(spec=GcpEnvironmentChecker)
    with (
        patch("common.deployers.dataform.deployer.warn_partition_drift") as mock_drift,
        patch("common.deployers.dataform.deployer.GcpEnvironmentChecker") as mock_checker_cls,
    ):
        deployer = DataformDeployer(client=MagicMock(), env_checker=checker)
        deployer.preflight(ws, ws.global_config.deployment.targets)

    mock_checker_cls.assert_not_called()
    checker.validate_deployment_targets.assert_called_once_with(
        additional_apis={"proj-df": {"dataform.googleapis.com"}}
    )
    mock_drift.assert_called_once_with(ws)


def test_dataform_deployer_preflight_with_no_targets_is_a_noop() -> None:
    ws = _workspace([])
    checker = MagicMock(spec=GcpEnvironmentChecker)
    with patch("common.deployers.dataform.deployer.warn_partition_drift") as mock_drift:
        deployer = DataformDeployer(client=MagicMock(), env_checker=checker)
        deployer.preflight(ws, [])

    checker.validate_deployment_targets.assert_not_called()
    mock_drift.assert_not_called()


def test_dataform_deployer_preflight_provisions_with_the_flags_of_its_checker() -> None:
    ws = _workspace([_dataform_target("repo")])
    with (
        patch("common.deployers.dataform.deployer.warn_partition_drift"),
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager") as mock_bq_cls,
        patch("builtins.input") as mock_input,
    ):
        mock_su = mock_su_cls.return_value
        mock_su.is_api_enabled.return_value = False
        mock_su.enable_api.return_value = True
        mock_bq = mock_bq_cls.return_value
        created: set[tuple[str, str]] = set()

        def get_dataset(proj: str, ds: str) -> object | None:
            return MagicMock(location="US") if (proj, ds) in created else None

        def create_dataset(proj: str, ds: str, location: str) -> bool:
            created.add((proj, ds))
            return True

        mock_bq.get_dataset.side_effect = get_dataset
        mock_bq.create_dataset.side_effect = create_dataset
        mock_bq.is_dataset_in_location.return_value = True

        checker = GcpEnvironmentChecker(ws.global_config, enable_apis=True, create_datasets=True)
        deployer = DataformDeployer(client=MagicMock(), env_checker=checker)
        deployer.preflight(ws, ws.global_config.deployment.targets)

        mock_input.assert_not_called()
        assert {c.args for c in mock_su.enable_api.call_args_list} == {
            ("proj-tgt", "bigquery.googleapis.com"),
            ("proj-df", "dataform.googleapis.com"),
        }
        assert created == {("proj-tgt", "ds_tgt"), ("proj-tgt", "dataform_assertions")}


def test_dataform_deployer_preflight_rejects_a_non_dataform_target() -> None:
    ws = _workspace([_GIT_TARGET])
    checker = MagicMock(spec=GcpEnvironmentChecker)
    deployer = DataformDeployer(client=MagicMock(), env_checker=checker)

    with pytest.raises(CortexDeployError, match="DataformDeploymentTargetConfig"):
        deployer.preflight(ws, ws.global_config.deployment.targets)

    checker.validate_deployment_targets.assert_not_called()


def test_dataform_deployer_without_a_checker_prompts_before_provisioning() -> None:
    ws = _workspace([_dataform_target("repo")])
    with (
        patch("common.deployers.dataform.deployer.warn_partition_drift"),
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager"),
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="n") as mock_input,
    ):
        mock_su_cls.return_value.is_api_enabled.return_value = False
        deployer = DataformDeployer(client=MagicMock())

        with pytest.raises(CortexGcpError, match="are required but not enabled"):
            deployer.preflight(ws, ws.global_config.deployment.targets)

        mock_input.assert_called_once()
        mock_su_cls.return_value.enable_api.assert_not_called()


def test_orchestrator_takes_the_telemetry_logger_from_the_deployer_it_built(
    tmp_path: pathlib.Path,
) -> None:
    event_logger = MagicMock()

    class _TelemetryDeployer(_RecordingDeployer):
        @classmethod
        def create_telemetry_logger(cls, workspace: Any, target: Any) -> Any:
            return event_logger

    ws = _workspace([_GIT_TARGET])
    ws.foundations = []
    ws.products = []
    orchestrator = DeploymentOrchestrator(
        workspace=ws,
        output_dir=tmp_path,
        deployer_factories={"git": _TelemetryDeployer},
    )

    with patch(
        "common.deployers.git.deployer.GitDeployer.create_telemetry_logger"
    ) as mock_built_in:
        assert orchestrator.execute_deployments() is True

    # The logger comes from the supplied deployer, not from the built-in one of that type.
    mock_built_in.assert_not_called()
    event_logger.log_batch_deployed_status.assert_called_once_with(optional_extensions=[])


def test_orchestrator_rejects_a_target_type_without_a_deployer(tmp_path: pathlib.Path) -> None:
    orchestrator = DeploymentOrchestrator(
        workspace=_workspace([]),
        output_dir=tmp_path,
        deployer_factories={"custom": _RecordingDeployer},
    )

    with pytest.raises(CortexDeployError, match="Unsupported deployment target type 'nope'") as exc:
        orchestrator._get_deployer("nope")

    # The hint lists every type the orchestrator can build, including the supplied one.
    assert exc.value.hint == "Supported deployment target types are: custom, dataform, git."
