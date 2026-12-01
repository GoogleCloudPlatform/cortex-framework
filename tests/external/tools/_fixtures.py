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

"""Shared test fixtures and helpers for CLI tool tests."""

from __future__ import annotations

from typing import Any

from common.schemas.config_schema import GlobalConfig

GIT_DEPLOYMENT: dict[str, Any] = {
    "targets": [
        {
            "type": "git",
            "enabled": True,
            "targetSettings": {"repositoryUrl": "https://example.com/repo.git"},
        }
    ]
}

DATAFORM_DEPLOYMENT: dict[str, Any] = {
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
        }
    ]
}


def make_global_config(deployment: dict[str, Any] | None = None) -> GlobalConfig:
    """Builds a minimal GlobalConfig with optional deployment block for CLI tests."""
    raw: dict[str, Any] = {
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
        }
    }
    if deployment is not None:
        raw["deployment"] = deployment
    return GlobalConfig.model_validate(raw)
