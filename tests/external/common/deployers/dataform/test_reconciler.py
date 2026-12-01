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

"""Unit tests for DataformWorkspaceReconciler."""

from unittest.mock import MagicMock

import pytest

from common.deployers.dataform.services.reconciler import DataformWorkspaceReconciler

# Constants
PROJECT = "test-project"
REGION = "us-central1"
REPO = "test-repo"
WORKSPACE = "test-workspace"


@pytest.fixture
def client():
    """Fixture to provide a mocked DataformClient."""
    mock = MagicMock()
    return mock


@pytest.fixture
def reconciler(client):
    """Fixture to provide a DataformWorkspaceReconciler instance."""
    return DataformWorkspaceReconciler(client=client)


def test_calculate_differences(reconciler):
    local_files = {"a.sql", "b.sql"}
    local_dirs = {"dir1", "dir2"}
    remote_files = {"a.sql", "c.sql"}
    remote_dirs = {"dir1", "dir3"}

    dirs_to_delete, files_to_delete = reconciler.calculate_differences(
        local_files, local_dirs, remote_files, remote_dirs
    )
    assert dirs_to_delete == ["dir3"]
    assert files_to_delete == {"c.sql"}


def test_discover_local_files(reconciler, tmp_path):
    (tmp_path / "a.sql").write_text("content")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "b.sql").write_text("content2")
    (tmp_path / ".df-credentials.json").write_text("secret")

    files = reconciler.discover_local_files(tmp_path)
    assert files == {"a.sql", "subdir/b.sql"}


def test_discover_local_files_system_ignored_files_immutable(reconciler, tmp_path):
    """Verifies that _SYSTEM_IGNORED_FILES cannot be bypassed by passing empty ignored_files."""
    (tmp_path / "a.sql").write_text("content")
    (tmp_path / ".df-credentials.json").write_text("secret")

    files = reconciler.discover_local_files(tmp_path, ignored_files=set())
    assert files == {"a.sql"}


def test_get_remote_files(reconciler, client):
    from google.cloud import dataform_v1beta1

    entry1 = dataform_v1beta1.DirectoryEntry(file="file1.sql")
    entry2 = dataform_v1beta1.DirectoryEntry(directory="subdir")
    entry3 = dataform_v1beta1.DirectoryEntry(file="subdir/file2.sql")

    client.query_directory_contents = MagicMock(side_effect=[[entry1, entry2], [entry3]])

    files, dirs = reconciler.get_remote_files(PROJECT, REGION, REPO, WORKSPACE)
    assert files == {"file1.sql", "subdir/file2.sql"}
    assert dirs == {"subdir"}


def test_verify_local_file_unchanged(reconciler, client, tmp_path):
    local_file = tmp_path / "a.sql"
    local_file.write_text("content")

    client.read_file = MagicMock(return_value=b"content")
    remote_files = {"a.sql"}

    res = reconciler.verify_local_file(
        PROJECT, REGION, REPO, WORKSPACE, tmp_path, remote_files, "a.sql"
    )
    assert res == ("a.sql", False, None)


def test_verify_local_file_needs_update(reconciler, client, tmp_path):
    local_file = tmp_path / "a.sql"
    local_file.write_text("content")

    client.read_file = MagicMock(return_value=b"old content")
    remote_files = {"a.sql"}

    res = reconciler.verify_local_file(
        PROJECT, REGION, REPO, WORKSPACE, tmp_path, remote_files, "a.sql"
    )
    assert res[0] == "a.sql"
    assert res[1] is True
    assert res[2] is not None


def test_verify_local_file_new(reconciler, tmp_path):
    local_file = tmp_path / "a.sql"
    local_file.write_text("content")
    remote_files: set[str] = set()

    res = reconciler.verify_local_file(
        PROJECT, REGION, REPO, WORKSPACE, tmp_path, remote_files, "a.sql"
    )
    assert res[0] == "a.sql"
    assert res[1] is True
    assert res[2] is not None


def test_verify_local_file_remote_read_exception_returns_none(reconciler, client, tmp_path):
    local_file = tmp_path / "a.sql"
    local_file.write_text("content")
    remote_files = {"a.sql"}

    client.read_file = MagicMock(side_effect=Exception("Unexpected API error"))

    res = reconciler.verify_local_file(
        PROJECT, REGION, REPO, WORKSPACE, tmp_path, remote_files, "a.sql"
    )
    assert res is None


def test_normalize_path():
    assert (
        DataformWorkspaceReconciler.normalize_path("/definitions/custom/") == "definitions/custom"
    )
    assert DataformWorkspaceReconciler.normalize_path("definitions/custom") == "definitions/custom"
    assert (
        DataformWorkspaceReconciler.normalize_path("definitions/custom/model.sqlx")
        == "definitions/custom/model.sqlx"
    )
    assert DataformWorkspaceReconciler.normalize_path(r"definitions\custom") == "definitions/custom"
    assert (
        DataformWorkspaceReconciler.normalize_path(r"\definitions\custom" + "\\")
        == "definitions/custom"
    )
    assert (
        DataformWorkspaceReconciler.normalize_path(r"definitions\custom\model.sqlx")
        == "definitions/custom/model.sqlx"
    )
    assert (
        DataformWorkspaceReconciler.normalize_path(r"definitions/custom\sub")
        == "definitions/custom/sub"
    )


def test_is_ignored_path():
    ignored = ["definitions/custom", "includes/secret.js"]

    # Exact and nested matches
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/custom", ignored) is True
    assert (
        DataformWorkspaceReconciler.is_ignored_path("definitions/custom/model.sqlx", ignored)
        is True
    )
    assert (
        DataformWorkspaceReconciler.is_ignored_path("definitions/custom/sub/model.sqlx", ignored)
        is True
    )
    assert DataformWorkspaceReconciler.is_ignored_path("includes/secret.js", ignored) is True

    # Cross-platform Windows backslashes
    assert (
        DataformWorkspaceReconciler.is_ignored_path(
            "definitions/custom/model.sqlx", [r"definitions\custom"]
        )
        is True
    )
    assert (
        DataformWorkspaceReconciler.is_ignored_path(
            r"definitions\custom\model.sqlx", ["definitions/custom"]
        )
        is True
    )

    # Prefix collisions that must NOT be ignored
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/customer", ignored) is False
    assert (
        DataformWorkspaceReconciler.is_ignored_path("definitions/customer/model.sqlx", ignored)
        is False
    )
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/custom_xyz", ignored) is False
    assert (
        DataformWorkspaceReconciler.is_ignored_path("definitions/custom_xyz/model.sqlx", ignored)
        is False
    )
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/custom_test", ignored) is False
    assert DataformWorkspaceReconciler.is_ignored_path("definitions", ignored) is False

    # Empty or None ignored_paths
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/custom", []) is False
    assert DataformWorkspaceReconciler.is_ignored_path("definitions/custom", None) is False


def test_get_remote_files_prefix_collision_not_ignored(reconciler, client):
    """Verifies that sibling directories starting with 'custom' are traversed."""
    from google.cloud import dataform_v1beta1

    # Root entries
    entry_custom = dataform_v1beta1.DirectoryEntry(directory="definitions/custom")
    entry_customer = dataform_v1beta1.DirectoryEntry(directory="definitions/customer")
    entry_custom_xyz = dataform_v1beta1.DirectoryEntry(directory="definitions/custom_xyz")

    # Sub-directory entries
    entry_customer_file = dataform_v1beta1.DirectoryEntry(file="definitions/customer/c.sql")
    entry_custom_xyz_file = dataform_v1beta1.DirectoryEntry(file="definitions/custom_xyz/x.sql")

    # query_directory_contents calls:
    # 1. Root (""): returns [entry_custom, entry_customer, entry_custom_xyz]
    # 2. "definitions/customer": returns [entry_customer_file]
    # 3. "definitions/custom_xyz": returns [entry_custom_xyz_file]
    # ("definitions/custom" should be skipped)
    client.query_directory_contents = MagicMock(
        side_effect=[
            [entry_custom, entry_customer, entry_custom_xyz],
            [entry_customer_file],
            [entry_custom_xyz_file],
        ]
    )

    files, dirs = reconciler.get_remote_files(
        PROJECT, REGION, REPO, WORKSPACE, ignored_paths=["definitions/custom"]
    )

    assert "definitions/custom" not in dirs
    assert "definitions/customer" in dirs
    assert "definitions/custom_xyz" in dirs
    assert files == {"definitions/customer/c.sql", "definitions/custom_xyz/x.sql"}


def test_get_remote_files_empty_ignored_paths(reconciler, client):
    """Verifies that empty ignored_paths traverses definitions/custom."""
    from google.cloud import dataform_v1beta1

    entry_custom = dataform_v1beta1.DirectoryEntry(directory="definitions/custom")
    entry_custom_file = dataform_v1beta1.DirectoryEntry(file="definitions/custom/c.sql")

    client.query_directory_contents = MagicMock(
        side_effect=[
            [entry_custom],
            [entry_custom_file],
        ]
    )

    files, dirs = reconciler.get_remote_files(PROJECT, REGION, REPO, WORKSPACE, ignored_paths=[])

    assert "definitions/custom" in dirs
    assert files == {"definitions/custom/c.sql"}


def test_discover_local_files_bi_directional_exclusion(reconciler, tmp_path):
    """Verifies that local files in ignored_paths are excluded from discovery."""
    (tmp_path / "a.sql").write_text("content")
    (tmp_path / "definitions" / "custom").mkdir(parents=True)
    (tmp_path / "definitions" / "custom" / "custom_model.sql").write_text("custom")
    (tmp_path / "definitions" / "customer").mkdir(parents=True)
    (tmp_path / "definitions" / "customer" / "customer_model.sql").write_text("customer")
    (tmp_path / "definitions" / "custom_xyz").mkdir(parents=True)
    (tmp_path / "definitions" / "custom_xyz" / "xyz_model.sql").write_text("xyz")

    files = reconciler.discover_local_files(tmp_path, ignored_paths=["definitions/custom"])

    assert "a.sql" in files
    assert "definitions/customer/customer_model.sql" in files
    assert "definitions/custom_xyz/xyz_model.sql" in files
    assert "definitions/custom/custom_model.sql" not in files


def test_calculate_differences_respects_custom_ignored_paths(reconciler):
    """Verifies calculate_differences does not delete ignored remote paths."""
    local_files = {"a.sql"}
    local_dirs = set()
    remote_files = {
        "a.sql",
        "definitions/custom/custom.sql",
        "definitions/customer/cust.sql",
        "old_model.sql",
    }
    remote_dirs = {"definitions/custom", "definitions/customer"}

    dirs_to_delete, files_to_delete = reconciler.calculate_differences(
        local_files,
        local_dirs,
        remote_files,
        remote_dirs,
        ignored_paths=["definitions/custom"],
    )

    assert "definitions/custom" not in dirs_to_delete
    assert "definitions/customer" in dirs_to_delete
    assert "definitions/custom/custom.sql" not in files_to_delete
    assert "definitions/customer/cust.sql" in files_to_delete
    assert "old_model.sql" in files_to_delete


def test_reconcile_workspace_plumbs_ignored_paths(reconciler, client, tmp_path):
    """Verifies reconcile_workspace uses settings.ignored_paths."""
    from google.cloud import dataform_v1beta1

    from common.schemas.config_schema import DataformTargetSettings

    settings = DataformTargetSettings.model_validate(
        {
            "repositoryProjectId": PROJECT,
            "repositoryRegion": REGION,
            "repositoryName": REPO,
            "workspaceName": WORKSPACE,
            "ignoredPaths": ["definitions/sandbox"],
        }
    )

    (tmp_path / "root.sql").write_text("select 1;")
    (tmp_path / "definitions" / "sandbox").mkdir(parents=True)
    (tmp_path / "definitions" / "sandbox" / "test.sql").write_text("select 2;")

    entry_sandbox = dataform_v1beta1.DirectoryEntry(directory="definitions/sandbox")
    entry_root = dataform_v1beta1.DirectoryEntry(file="root.sql")
    client.query_directory_contents = MagicMock(return_value=[entry_root, entry_sandbox])
    client.read_file = MagicMock(return_value=b"select 1;")

    success = reconciler.reconcile_workspace(tmp_path, settings)
    assert success is True
    # The sandbox directory should be skipped during traversal
    assert client.query_directory_contents.call_count == 1
    # root.sql is unchanged, so write_file shouldn't be called for it
    client.write_file.assert_not_called()
