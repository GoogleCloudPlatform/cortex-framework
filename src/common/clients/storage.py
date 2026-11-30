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

from typing import Any

from google.cloud import storage  # type: ignore[attr-defined,import-untyped]


class StorageManager:
    """Manages GCS storage client initialization required for sample data seeding."""

    def __init__(
        self,
        project_id: str | None = None,
        client: storage.Client | None = None,
    ):
        """Initializes the StorageManager.

        Args:
            project_id: The GCP project ID to bind this client to.
            client: A pre-configured GCS client. If None, a default client
              will be initialized.
        """
        self._client = client or storage.Client(project=project_id)

    def list_blobs(self, bucket_or_name: str, *, prefix: str | None = None) -> Any:
        """Lists blobs in a GCS bucket with an optional prefix filter."""
        return self._client.list_blobs(bucket_or_name, prefix=prefix)
