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

"""Unit tests for DataCatalogClient."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound
from google.cloud import datacatalog_v1

from common.clients.datacatalog import DataCatalogClient, parse_policy_tag_uri


def test_datacatalog_parse_and_get_policy_tag() -> None:
    uri = "projects/my-sec-proj/locations/us/taxonomies/123/policyTags/456"
    parts = parse_policy_tag_uri(uri)
    assert parts.project == "my-sec-proj"
    assert parts.location == "us"
    assert parts.taxonomy_id == "123"
    assert parts.policy_tag_id == "456"
    assert parts.taxonomy_name == "projects/my-sec-proj/locations/us/taxonomies/123"

    with pytest.raises(ValueError, match="Invalid Policy Tag URI"):
        parse_policy_tag_uri("projects/my-sec-proj/taxonomies/123")

    gapic = MagicMock()
    gapic.get_policy_tag.return_value = datacatalog_v1.PolicyTag(
        name="projects/987654321/locations/us/taxonomies/123/policyTags/456",
        display_name="Customer Email",
    )
    client = DataCatalogClient(client=gapic)
    info = client.get_policy_tag(uri)
    assert info is not None
    assert info.name == "projects/987654321/locations/us/taxonomies/123/policyTags/456"
    assert info.taxonomy_name == "projects/987654321/locations/us/taxonomies/123"
    assert info.project == "987654321"
    assert info.location == "us"
    assert info.display_name == "Customer Email"
    assert info.configured_uri == uri

    gapic.get_policy_tag.side_effect = NotFound("missing")
    assert client.get_policy_tag(uri) is None


def test_datacatalog_get_taxonomy_checks_fine_grained_access_control() -> None:
    tax_name = "projects/987654321/locations/us/taxonomies/123"
    gapic = MagicMock()
    gapic.get_taxonomy.return_value = datacatalog_v1.Taxonomy(
        name=tax_name,
        display_name="Enforced Taxonomy",
        activated_policy_types=[datacatalog_v1.Taxonomy.PolicyType.FINE_GRAINED_ACCESS_CONTROL],
    )
    client = DataCatalogClient(client=gapic)
    enforced = client.get_taxonomy(tax_name)
    assert enforced is not None
    assert enforced.name == tax_name
    assert enforced.display_name == "Enforced Taxonomy"
    assert enforced.fine_grained_access_enabled is True

    gapic.get_taxonomy.return_value = datacatalog_v1.Taxonomy(
        name=tax_name,
        display_name="Classification Only",
        activated_policy_types=[],
    )
    unenforced = client.get_taxonomy(tax_name)
    assert unenforced is not None
    assert unenforced.fine_grained_access_enabled is False

    gapic.get_taxonomy.side_effect = NotFound("missing taxonomy")
    assert client.get_taxonomy(tax_name) is None
