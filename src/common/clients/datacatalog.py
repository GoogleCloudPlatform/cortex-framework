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

"""Client for Google Cloud Data Catalog PolicyTagManager API.

Wraps ``google.cloud.datacatalog_v1`` and exposes proto-free dataclasses for
Policy Tag preflight validation.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Final

from google.api_core import exceptions as api_exceptions
from google.cloud import datacatalog_v1

from common.schemas.security_schema import POLICY_TAG_URI_RE

logger = logging.getLogger(__name__)

API_TIMEOUT_SECONDS: Final[float] = 30.0


@dataclasses.dataclass(frozen=True)
class PolicyTagParts:
    """Parsed components of a Data Catalog Policy Tag URI."""

    project: str
    location: str
    taxonomy_id: str
    policy_tag_id: str

    @property
    def taxonomy_name(self) -> str:
        """Returns ``projects/{project}/locations/{location}/taxonomies/{taxonomy_id}``."""
        return f"projects/{self.project}/locations/{self.location}/taxonomies/{self.taxonomy_id}"


@dataclasses.dataclass(frozen=True)
class PolicyTagInfo:
    """Normalized view of a Data Catalog PolicyTag resource."""

    name: str
    display_name: str
    taxonomy_name: str
    project: str
    location: str
    configured_uri: str


@dataclasses.dataclass(frozen=True)
class TaxonomyInfo:
    """Normalized view of a Data Catalog Taxonomy resource."""

    name: str
    display_name: str
    fine_grained_access_enabled: bool


def parse_policy_tag_uri(uri: str) -> PolicyTagParts:
    """Parses a Policy Tag URI into its project, location, taxonomy, and policyTag segments."""
    clean = uri.strip()
    m = POLICY_TAG_URI_RE.match(clean)
    if not m:
        raise ValueError(
            f"Invalid Policy Tag URI '{uri}': expected "
            "'projects/<project>/locations/<location>/taxonomies/<taxonomy>/policyTags/<tag>'."
        )
    return PolicyTagParts(
        project=m.group("project"),
        location=m.group("location"),
        taxonomy_id=m.group("taxonomy"),
        policy_tag_id=m.group("policy_tag"),
    )


class DataCatalogClient:
    """Encapsulates Data Catalog PolicyTagManager client interactions."""

    def __init__(
        self,
        client: datacatalog_v1.PolicyTagManagerClient | None = None,
        timeout: float = API_TIMEOUT_SECONDS,
    ) -> None:
        self._client = client
        self._timeout = timeout

    @property
    def client(self) -> datacatalog_v1.PolicyTagManagerClient:
        """Lazy-loaded PolicyTagManagerClient."""
        if self._client is None:
            self._client = datacatalog_v1.PolicyTagManagerClient()
        return self._client

    def get_policy_tag(self, uri: str) -> PolicyTagInfo | None:
        """Fetches a PolicyTag by resource name, returning ``None`` on ``NotFound``."""
        req_parts = parse_policy_tag_uri(uri)
        try:
            tag = self.client.get_policy_tag(name=uri.strip(), timeout=self._timeout)
        except api_exceptions.NotFound:
            return None

        canonical_name = tag.name or uri.strip()
        canon_m = POLICY_TAG_URI_RE.match(canonical_name)
        if canon_m:
            project = canon_m.group("project")
            location = canon_m.group("location")
            taxonomy_name = (
                f"projects/{project}/locations/{location}/taxonomies/{canon_m.group('taxonomy')}"
            )
        else:
            project = req_parts.project
            location = req_parts.location
            taxonomy_name = req_parts.taxonomy_name

        return PolicyTagInfo(
            name=canonical_name,
            display_name=tag.display_name or "",
            taxonomy_name=taxonomy_name,
            project=project,
            location=location,
            configured_uri=uri.strip(),
        )

    def get_taxonomy(self, taxonomy_name: str) -> TaxonomyInfo | None:
        """Fetches a Taxonomy by resource name, returning ``None`` on ``NotFound``."""
        clean_name = taxonomy_name.strip()
        try:
            tax = self.client.get_taxonomy(name=clean_name, timeout=self._timeout)
        except api_exceptions.NotFound:
            return None

        fg_enum = datacatalog_v1.Taxonomy.PolicyType.FINE_GRAINED_ACCESS_CONTROL
        raw_types = list(getattr(tax, "activated_policy_types", ()) or ())
        fg_enabled = any(
            pt == fg_enum or getattr(pt, "name", None) == "FINE_GRAINED_ACCESS_CONTROL"
            for pt in raw_types
        )
        return TaxonomyInfo(
            name=tax.name or clean_name,
            display_name=tax.display_name or "",
            fine_grained_access_enabled=fg_enabled,
        )
