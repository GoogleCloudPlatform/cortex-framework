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

"""Git workspace reconciler for synchronizing build output into repository target directory."""

import contextlib
import fnmatch
import hashlib
import logging
import os
import pathlib
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field

from common.errors import CortexGitSyncError

logger = logging.getLogger(__name__)


@dataclass
class ReconcileResult:
    """Summary of changes performed during reconciliation."""

    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        """Returns True if any files were added, modified, or deleted."""
        return bool(self.added or self.modified or self.deleted)

    @property
    def total_changes(self) -> int:
        """Returns the total number of mutated files."""
        return len(self.added) + len(self.modified) + len(self.deleted)


class GitWorkspaceReconciler:
    """Synchronizes compiled artifacts from dist/ into the repository working tree."""

    @staticmethod
    def compute_sha256(file_path: pathlib.Path) -> str:
        """Computes the SHA-256 hex digest of a file.

        Args:
            file_path: Path to the file to hash.

        Returns:
            Lowercase hexadecimal SHA-256 digest string.
        """
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()

    @classmethod
    def is_ignored(cls, relative_path_str: str, ignore_patterns: Sequence[str] | None) -> bool:
        """Checks whether a relative path matches `.git` or any user-configured ignore patterns.

        Args:
            relative_path_str: Relative path from the target directory root.
            ignore_patterns: Sequence of glob patterns to preserve.

        Returns:
            True if the path is `.git` or matches any ignore pattern, False otherwise.
        """
        normalized = relative_path_str.replace("\\", "/")
        pure_path = pathlib.PurePosixPath(normalized)
        parts = pure_path.parts
        if ".git" in parts:
            return True
        name = pure_path.name

        for pattern in ignore_patterns or []:
            clean = pattern.replace("\\", "/").rstrip("/")
            if not clean:
                continue
            # Check against filename (e.g. README.md matches README*)
            if fnmatch.fnmatch(name, clean):
                return True
            # Check against full relative path (e.g. .github/workflows/deploy.yml matches .github*)
            if fnmatch.fnmatch(normalized, clean):
                return True
            # Check against directory components
            if any(fnmatch.fnmatch(part, clean) for part in parts):
                return True
            # Check against parent directory paths (e.g. definitions/custom/foo.sqlx
            # matches definitions/custom)
            if any(
                fnmatch.fnmatch(parent.as_posix(), clean)
                for parent in pure_path.parents
                if parent != pathlib.PurePosixPath(".")
            ):
                return True

        return False

    def find_obsolete_files(
        self,
        dist_dir: pathlib.Path,
        working_tree: pathlib.Path,
        target_dir: str = "",
        ignore_patterns: Sequence[str] | None = None,
    ) -> list[str]:
        """Identifies files in target_dir that no longer exist in dist_dir.

        Protects preserved `.git` metadata and configured ignore patterns.

        Args:
            dist_dir: Directory containing compiled artifacts.
            working_tree: Root of Git working tree.
            target_dir: Subdirectory within working_tree (empty for root).
            ignore_patterns: User patterns protected from deletion.

        Returns:
            List of relative paths to obsolete files.
        """
        destination_dir = working_tree / target_dir if target_dir else working_tree
        if not destination_dir.exists():
            return []

        patterns = ignore_patterns or []
        obsolete: list[str] = []

        for root, dirs, files in os.walk(destination_dir):
            if ".git" in dirs:
                dirs.remove(".git")  # Do not walk into .git
            for file_name in files:
                if file_name == ".git":
                    continue
                absolute_path = pathlib.Path(root) / file_name
                relative_to_destination = os.path.relpath(absolute_path, destination_dir)
                relative_path_str = relative_to_destination.replace("\\", "/")

                # Skip protected files
                if self.is_ignored(relative_path_str, patterns):
                    continue

                source_file = dist_dir / relative_to_destination
                if not source_file.exists():
                    obsolete.append(relative_path_str)

        return sorted(obsolete)

    def plan_reconciliation(
        self,
        dist_dir: pathlib.Path,
        working_tree: pathlib.Path,
        target_dir: str = "",
        ignore_patterns: Sequence[str] | None = None,
    ) -> ReconcileResult:
        """Computes a reconciliation plan without mutating the working tree.

        Args:
            dist_dir: Source directory containing compiled Dataform package.
            working_tree: Root of the cloned Git working tree.
            target_dir: Relative subdirectory within working_tree.
            ignore_patterns: Globs protected from overwriting or deletion.

        Returns:
            ReconcileResult containing planned added, modified, deleted, and unchanged files.
        """
        destination_dir = working_tree / target_dir if target_dir else working_tree
        patterns = ignore_patterns or []
        plan = ReconcileResult()

        if dist_dir.exists():
            for root, dirs, files in os.walk(dist_dir):
                if ".git" in dirs:
                    dirs.remove(".git")
                for file_name in files:
                    if file_name == ".git":
                        continue
                    source_file = pathlib.Path(root) / file_name
                    relative_path = os.path.relpath(source_file, dist_dir)
                    relative_path_str = relative_path.replace("\\", "/")

                    if self.is_ignored(relative_path_str, patterns):
                        if (destination_dir / relative_path).exists():
                            plan.unchanged.append(relative_path_str)
                        continue

                    target_file = destination_dir / relative_path
                    if target_file.exists():
                        if self.compute_sha256(source_file) != self.compute_sha256(target_file):
                            plan.modified.append(relative_path_str)
                        else:
                            plan.unchanged.append(relative_path_str)
                    else:
                        plan.added.append(relative_path_str)

        plan.added.sort()
        plan.modified.sort()
        plan.unchanged.sort()
        plan.deleted = self.find_obsolete_files(
            dist_dir=dist_dir,
            working_tree=working_tree,
            target_dir=target_dir,
            ignore_patterns=patterns,
        )
        return plan

    def reconcile(
        self,
        dist_dir: pathlib.Path,
        working_tree: pathlib.Path,
        target_dir: str = "",
        ignore_patterns: Sequence[str] | None = None,
        plan: ReconcileResult | None = None,
    ) -> ReconcileResult:
        """Synchronizes dist_dir into working_tree/target_dir.

        Args:
            dist_dir: Source directory containing compiled Dataform package.
            working_tree: Root of the cloned Git working tree.
            target_dir: Relative subdirectory within working_tree.
            ignore_patterns: Globs protected from overwriting or deletion.
            plan: Optional precomputed reconciliation plan from `plan_reconciliation()`.

        Returns:
            ReconcileResult containing lists of added, modified, deleted, unchanged files.

        Raises:
            CortexGitSyncError: If file synchronization fails.
        """
        destination_dir = working_tree / target_dir if target_dir else working_tree
        try:
            destination_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise CortexGitSyncError(
                f"Failed to create target directory '{destination_dir}': {e}",
                hint="Verify filesystem write permissions in the working directory.",
            ) from e

        try:
            computed_plan = plan or self.plan_reconciliation(
                dist_dir=dist_dir,
                working_tree=working_tree,
                target_dir=target_dir,
                ignore_patterns=ignore_patterns,
            )
            result = ReconcileResult(
                unchanged=list(computed_plan.unchanged),
            )

            # 1. Copy new and modified files from dist_dir
            for paths, target_list in (
                (computed_plan.added, result.added),
                (computed_plan.modified, result.modified),
            ):
                for relative_path_str in paths:
                    source_file = dist_dir / relative_path_str
                    target_file = destination_dir / relative_path_str
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source_file, target_file)
                    target_list.append(relative_path_str)

            # 2. Prune obsolete files in destination_dir
            for relative_path_str in computed_plan.deleted:
                file_to_remove = destination_dir / relative_path_str
                file_to_remove.unlink()
                result.deleted.append(relative_path_str)

            # 3. Clean up any empty directories inside destination_dir
            self._cleanup_empty_dirs(destination_dir)

        except CortexGitSyncError:
            raise
        except (OSError, shutil.Error) as e:
            raise CortexGitSyncError(
                f"File reconciliation failed: {e}",
                hint="Check directory permissions and available disk space.",
            ) from e

        logger.info(
            "Reconciliation complete: %d added, %d modified, %d deleted, %d unchanged.",
            len(result.added),
            len(result.modified),
            len(result.deleted),
            len(result.unchanged),
        )
        return result

    def _cleanup_empty_dirs(self, directory: pathlib.Path) -> None:
        """Removes empty directories recursively, preserving .git.

        Args:
            directory: Root directory to prune empty subdirectories within.
        """
        for root, dirs, _ in os.walk(directory, topdown=False):
            if ".git" in pathlib.Path(root).parts:
                continue
            for d in dirs:
                if d == ".git":
                    continue
                dir_path = pathlib.Path(root) / d
                with contextlib.suppress(OSError):
                    # rmdir only removes if empty
                    dir_path.rmdir()
