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

"""Unit tests for EphemeralDistWorkspace build directory lifecycle."""

import pathlib

import pytest

from common.services.ephemeral_workspace import EphemeralDistWorkspace


def test_ephemeral_dist_workspace_lifecycle(tmp_path: pathlib.Path):
    """Verify ephemeral workspace is created and cleaned up on context exit."""
    created_path = None
    with EphemeralDistWorkspace(workspace_root=tmp_path) as dist_path:
        assert dist_path.exists()
        assert ".tmp_dist" in str(dist_path)
        # Write dummy build artifact
        (dist_path / "dummy.sqlx").write_text("SELECT 1", encoding="utf-8")
        assert (dist_path / "dummy.sqlx").exists()
        created_path = dist_path

    # Directory must be deleted after exiting context
    assert not created_path.exists()


def test_ephemeral_dist_workspace_keep_temp(tmp_path: pathlib.Path):
    """Verify ephemeral workspace is preserved when keep_temp=True."""
    created_path = None
    with EphemeralDistWorkspace(workspace_root=tmp_path, keep_temp=True) as dist_path:
        assert dist_path.exists()
        (dist_path / "dummy.sqlx").write_text("SELECT 1", encoding="utf-8")
        created_path = dist_path

    # Directory must still exist
    assert created_path.exists()
    assert (created_path / "dummy.sqlx").exists()


def test_ephemeral_dist_workspace_cleanup_on_exception(tmp_path: pathlib.Path):
    """Verify ephemeral workspace is cleaned up even if exception is raised in block."""
    created_path = None
    with (
        pytest.raises(RuntimeError),
        EphemeralDistWorkspace(workspace_root=tmp_path) as dist_path,
    ):
        created_path = dist_path
        assert dist_path.exists()
        raise RuntimeError("Simulated build failure")

    assert created_path is not None
    assert not created_path.exists()
