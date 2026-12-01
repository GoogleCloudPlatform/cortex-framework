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

"""Pytest configuration and global fixtures."""

import importlib
import logging
import os
import pathlib
import sys
from collections.abc import Sequence
from unittest.mock import patch

import pytest
from google.api_core.client_options import ClientOptions
from google.auth.credentials import AnonymousCredentials
from google.cloud import bigquery

logger = logging.getLogger(__name__)

_CORTEX_CHECKOUT_MARKER = pathlib.Path("common") / "services" / "namespace_import.py"


def _is_foreign_cortex_checkout_path(
    candidate: pathlib.Path,
    active_repo_root: pathlib.Path,
) -> bool:
    """Returns True if ``candidate`` belongs to another Cortex checkout outside active root."""
    try:
        resolved = candidate.resolve()
    except (OSError, ValueError):
        return False

    if resolved == active_repo_root or resolved.is_relative_to(active_repo_root):
        return False
    if "site-packages" in resolved.parts or "dist-packages" in resolved.parts:
        return False

    return (
        (resolved / _CORTEX_CHECKOUT_MARKER).is_file()
        or (
            resolved.name == "data_modules"
            and (resolved.parent / _CORTEX_CHECKOUT_MARKER).is_file()
        )
        or (resolved / "src" / _CORTEX_CHECKOUT_MARKER).is_file()
    )


def prune_foreign_cortex_checkout_paths(
    sys_path: Sequence[str],
    repo_root_path: pathlib.Path,
) -> list[str]:
    """Strips foreign Cortex worktree paths from ``sys_path`` and ensures active repo dirs."""
    resolved_root = repo_root_path.resolve()
    kept: list[str] = []
    for entry in sys_path:
        target = pathlib.Path(entry) if entry else pathlib.Path.cwd()
        if _is_foreign_cortex_checkout_path(target, resolved_root):
            continue
        kept.append(entry)

    required = (
        str(resolved_root / "src"),
        str(resolved_root / "src" / "data_modules"),
        str(resolved_root),
    )
    existing_resolved: set[pathlib.Path] = set()
    for entry in kept:
        try:
            existing_resolved.add((pathlib.Path(entry) if entry else pathlib.Path.cwd()).resolve())
        except (OSError, ValueError):
            continue

    to_prepend = [req for req in required if pathlib.Path(req).resolve() not in existing_resolved]
    return [*to_prepend, *kept]


def pytest_configure(config: pytest.Config) -> None:
    """Configure pytest session, isolating sys.path from shared-.venv foreign git worktrees."""
    del config
    repo_root_path = pathlib.Path(__file__).resolve().parent.parent
    sys.path[:] = prune_foreign_cortex_checkout_paths(sys.path, repo_root_path)
    importlib.invalidate_caches()


@pytest.fixture(scope="session")
def bq_client() -> bigquery.Client:
    """Provide a default BigQuery client for tests.

    If BIGQUERY_EMULATOR_HOST is set (e.g., http://127.0.0.1:9050), this client
    points to the local emulator, allowing for offline hermetic testing of
    Dataform SQL logic without incurring cloud costs.
    """
    emulator_host = os.environ.get("BIGQUERY_EMULATOR_HOST")
    if emulator_host:
        ops = ClientOptions(api_endpoint=emulator_host)
        return bigquery.Client(
            project="test-project",
            credentials=AnonymousCredentials(),
            client_options=ops,
        )
    return bigquery.Client()


@pytest.fixture(scope="session")
def repo_root(request) -> pathlib.Path:
    """Returns the root of the repository using pytest's native rootdir discovery."""
    return pathlib.Path(request.config.rootdir)


@pytest.fixture(autouse=True)
def mock_telemetry_logger(request):
    """Mocks EventLogger and resets TelemetryConsentManager runtime state for every test."""
    from common.services.telemetry.consent_manager import TelemetryConsentManager

    TelemetryConsentManager.set_runtime_disabled(False)
    try:
        if "test_telemetry_logger" in request.node.nodeid:
            yield
            return

        with patch("common.services.telemetry.telemetry_logger.EventLogger") as mock_logger:
            yield mock_logger
    finally:
        TelemetryConsentManager.set_runtime_disabled(False)


@pytest.fixture(autouse=True)
def restore_namespace_mounts():
    """Restore LocalNamespaceFinder to its default workspace state after tests mutate mounts."""
    from common.services.namespace_import import LocalNamespaceFinder

    if LocalNamespaceFinder.has_active_overrides():
        LocalNamespaceFinder.reconcile(())
    yield
    if LocalNamespaceFinder.has_active_overrides():
        LocalNamespaceFinder.reconcile(())
