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

import logging
import pathlib
import shutil
import uuid

logger = logging.getLogger(__name__)


class EphemeralDistWorkspace:
    """Context manager managing an ephemeral build workspace in .cortex/.tmp_dist/.

    Guarantees automatic cleanup of generated Dataform build directories
    upon context exit, unless keep_temp is explicitly requested.
    """

    def __init__(
        self,
        workspace_root: pathlib.Path | None = None,
        keep_temp: bool = False,
    ) -> None:
        """Initializes the ephemeral workspace.

        Args:
            workspace_root: Root directory of workspace. Defaults to cwd.
            keep_temp: If True, preserves temporary build directory after exit.
        """
        self.workspace_root = (workspace_root or pathlib.Path.cwd()).resolve()
        self.keep_temp = keep_temp
        session_id = uuid.uuid4().hex[:8]
        self.path = self.workspace_root / ".cortex" / ".tmp_dist" / f"build_{session_id}"

    def __enter__(self) -> pathlib.Path:
        """Creates the ephemeral directory and returns its path."""
        self.path.mkdir(parents=True, exist_ok=True)
        logger.debug("Created ephemeral dist workspace at %s", self.path)
        return self.path

    def __exit__(
        self, exc_type: type | None, exc_val: Exception | None, exc_tb: object | None
    ) -> None:
        """Cleans up the ephemeral directory unless keep_temp is set."""
        if not self.keep_temp and self.path.exists():
            try:
                shutil.rmtree(self.path, ignore_errors=True)
                logger.debug("Cleaned up ephemeral dist workspace at %s", self.path)
            except Exception as e:
                logger.warning("Failed to clean up ephemeral workspace %s: %s", self.path, e)
