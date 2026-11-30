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

from pathlib import Path

from common.deployers.git.services.reconciler import GitWorkspaceReconciler


def test_reconciler_initial_clean_sync(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")
    (dist_dir / "definitions").mkdir()
    (dist_dir / "definitions" / "model1.sqlx").write_text("SELECT 1;\n")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    reconciler = GitWorkspaceReconciler()
    result = reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)

    assert result.has_changes is True
    assert set(result.added) == {"workflow_settings.yaml", "definitions/model1.sqlx"}
    assert result.modified == []
    assert result.deleted == []
    assert (repo_dir / "workflow_settings.yaml").exists()
    assert (repo_dir / "definitions" / "model1.sqlx").exists()


def test_reconciler_idempotent_no_op(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "dataform.json").write_text('{"defaultSchema": "cortex"}\n')

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    reconciler = GitWorkspaceReconciler()
    # First sync
    res1 = reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)
    assert res1.has_changes is True
    assert len(res1.added) == 1

    # Second sync without any changes
    res2 = reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)
    assert res2.has_changes is False
    assert res2.added == []
    assert res2.modified == []
    assert res2.deleted == []
    assert res2.unchanged == ["dataform.json"]


def test_reconciler_modifications_and_deletions(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "model_a.sqlx").write_text("SELECT 'version1';\n")
    (dist_dir / "model_b.sqlx").write_text("SELECT 'to_delete';\n")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()

    reconciler = GitWorkspaceReconciler()
    reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)

    # Now update model_a, delete model_b, add model_c in dist
    (dist_dir / "model_a.sqlx").write_text("SELECT 'version2';\n")
    (dist_dir / "model_b.sqlx").unlink()
    (dist_dir / "model_c.sqlx").write_text("SELECT 'version1';\n")

    result = reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)
    assert result.has_changes is True
    assert result.modified == ["model_a.sqlx"]
    assert result.added == ["model_c.sqlx"]
    assert result.deleted == ["model_b.sqlx"]
    assert not (repo_dir / "model_b.sqlx").exists()
    assert (repo_dir / "model_c.sqlx").exists()


def test_reconciler_protects_git_and_configured_ignore_patterns(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    # Create .git directory and user files in repo
    (repo_dir / ".git").mkdir()
    (repo_dir / ".git" / "config").write_text("git config")
    (repo_dir / "README.md").write_text("# My Enterprise Repo")
    (repo_dir / ".gitignore").write_text("*.tmp")
    (repo_dir / "definitions").mkdir()
    (repo_dir / "definitions" / "custom_model.sqlx").write_text("CUSTOM MODEL")
    (repo_dir / "unignored_legacy.txt").write_text("SHOULD BE DELETED")

    reconciler = GitWorkspaceReconciler()
    result = reconciler.reconcile(
        dist_dir=dist_dir,
        working_tree=repo_dir,
        ignore_patterns=["README*", ".gitignore", "definitions/custom*"],
    )

    # .git and configured ignore_patterns must NOT be deleted, while unignored files are deleted
    assert (repo_dir / ".git" / "config").exists()
    assert (repo_dir / "README.md").exists()
    assert (repo_dir / ".gitignore").exists()
    assert (repo_dir / "definitions" / "custom_model.sqlx").exists()
    assert not (repo_dir / "unignored_legacy.txt").exists()
    assert result.deleted == ["unignored_legacy.txt"]


def test_reconciler_subdirectory_monorepo_isolation(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "model1.sqlx").write_text("SELECT 1;")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    # Sibling directory in monorepo
    sibling_dir = repo_dir / "pipelines" / "other_team"
    sibling_dir.mkdir(parents=True)
    (sibling_dir / "other.sql").write_text("OTHER TEAM SQL")

    target_subdir = "pipelines/cortex_sap"

    reconciler = GitWorkspaceReconciler()
    result = reconciler.reconcile(
        dist_dir=dist_dir,
        working_tree=repo_dir,
        target_dir=target_subdir,
    )

    assert result.added == ["model1.sqlx"]
    assert (repo_dir / target_subdir / "model1.sqlx").exists()
    # Sibling team's directory must remain intact
    assert (sibling_dir / "other.sql").exists()


def test_reconciler_protects_dot_git_file_and_precomputed_plan(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")
    # Even if dist_dir accidentally has a .git file, it must not be copied
    (dist_dir / ".git").write_text("accidental_dist_git_file")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    # Simulate worktree/submodule where .git is a regular file rather than a directory
    (repo_dir / ".git").write_text("gitdir: /path/to/actual/git/dir\n")

    reconciler = GitWorkspaceReconciler()
    assert reconciler.is_ignored(".git", []) is True
    assert reconciler.is_ignored("subdir/.git/config", []) is True

    plan = reconciler.plan_reconciliation(dist_dir=dist_dir, working_tree=repo_dir)
    assert ".git" not in plan.added
    assert ".git" not in plan.modified
    assert ".git" not in plan.deleted

    result = reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir, plan=plan)
    assert result == plan
    assert (repo_dir / ".git").read_text() == "gitdir: /path/to/actual/git/dir\n"
    assert (repo_dir / "workflow_settings.yaml").exists()


def test_reconciler_multi_segment_and_trailing_slash_ignore_patterns(tmp_path: Path):
    reconciler = GitWorkspaceReconciler()
    patterns = ["definitions/custom", ".github/"]

    assert reconciler.is_ignored("definitions/custom/my_view.sqlx", patterns) is True
    assert reconciler.is_ignored("definitions/custom/nested/deep.sqlx", patterns) is True
    assert reconciler.is_ignored(".github/workflows/ci.yml", patterns) is True
    assert reconciler.is_ignored("definitions/standard/my_view.sqlx", patterns) is False


def test_reconciler_unlink_oserror_raises_sync_error(tmp_path: Path, monkeypatch):
    import pytest

    from common.errors import CortexGitSyncError

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "keep.sqlx").write_text("SELECT 1;\n")

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    (repo_dir / "obsolete.sqlx").write_text("SELECT 0;\n")

    def fail_unlink(self, *args, **kwargs):
        raise PermissionError("Permission denied unlinking obsolete file")

    monkeypatch.setattr(Path, "unlink", fail_unlink)

    reconciler = GitWorkspaceReconciler()
    with pytest.raises(CortexGitSyncError, match="File reconciliation failed"):
        reconciler.reconcile(dist_dir=dist_dir, working_tree=repo_dir)
