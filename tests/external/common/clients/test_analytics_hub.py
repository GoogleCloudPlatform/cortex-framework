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

"""Unit tests for AnalyticsHubClient."""

from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound, PermissionDenied
from google.cloud import bigquery_analyticshub_v1 as ah

from common.clients.analytics_hub import (
    SUBSCRIPTION_STATE_ACTIVE,
    SUBSCRIPTION_STATE_STALE,
    AnalyticsHubClient,
)

LISTING = "projects/123456789012/locations/us-east4/dataExchanges/ex/listings/list1"
Replica = ah.Listing.BigQueryDatasetSource.Replica


def _listing(**overrides) -> ah.Listing:
    fields = dict(
        name=LISTING,
        display_name="Sample Listing",
        description="Long description",
        documentation="https://example.com/docs",
        primary_contact="leads@example.com",
        data_provider=ah.DataProvider(name="Example Provider"),
        publisher=ah.Publisher(name="Example Publisher"),
        categories=[ah.Listing.Category.CATEGORY_COMMERCE, ah.Listing.Category.CATEGORY_FINANCIAL],
        state=ah.Listing.State.ACTIVE,
        bigquery_dataset=ah.Listing.BigQueryDatasetSource(
            dataset="projects/111111111111/datasets/src",
            effective_replicas=[
                Replica(
                    location="US-EAST4",
                    replica_state=Replica.ReplicaState.READY_TO_USE,
                    primary_state=Replica.PrimaryState.PRIMARY_REPLICA,
                ),
                Replica(location="europe-west1", replica_state=Replica.ReplicaState.UNAVAILABLE),
            ],
        ),
    )
    fields.update(overrides)
    return ah.Listing(**fields)


def _subscription(name: str, dataset: str, state, listing: str = LISTING) -> ah.Subscription:
    resource = ah.Subscription.LinkedResource(linked_dataset=dataset, listing=listing)
    return ah.Subscription(
        name=name,
        listing=listing,
        state=state,
        linked_dataset_map={"projects/111111111111/datasets/src": resource},
        linked_resources=[resource],
    )


def test_normalize_listing_path():
    client = AnalyticsHubClient(client=MagicMock())

    cameo = (
        "333333333333.us.google_cloud_public_datasets_17e74966199.77226b19e50c40cfb24c6de2dbb16a4a"
    )
    expected = (
        "projects/333333333333/locations/us/dataExchanges/"
        "google_cloud_public_datasets_17e74966199/listings/77226b19e50c40cfb24c6de2dbb16a4a"
    )
    assert client.normalize_listing_path(cameo) == expected
    assert client.normalize_listing_path(f"https://analyticshub.googleapis.com/v1/{expected}") == (
        expected
    )
    assert client.normalize_listing_path(expected) == expected


def test_same_listing_ignores_project_id_vs_number():
    assert AnalyticsHubClient.same_listing(
        "projects/my-proj/locations/us/dataExchanges/ex/listings/l1",
        "projects/12345/locations/us/dataExchanges/ex/listings/l1",
    )
    assert not AnalyticsHubClient.same_listing(
        "projects/p/locations/us/dataExchanges/ex/listings/l1",
        "projects/p/locations/us/dataExchanges/ex/listings/l2",
    )


def test_get_listing_normalizes_proto_fields():
    gapic = MagicMock()
    gapic.get_listing.return_value = _listing()
    client = AnalyticsHubClient(client=gapic)

    info = client.get_listing(LISTING)

    gapic.get_listing.assert_called_once()
    assert gapic.get_listing.call_args.kwargs["name"] == LISTING
    assert info is not None
    assert info.display_name == "Sample Listing"
    assert info.data_provider == "Example Provider"
    assert info.publisher == "Example Publisher"
    assert info.categories == ("commerce", "financial")
    assert info.state == "ACTIVE"
    assert info.source_dataset == "projects/111111111111/datasets/src"
    # Only READY_TO_USE replicas count, lower-cased.
    assert info.available_locations == ("us-east4",)


def test_get_listing_without_replicas_has_unknown_locations():
    gapic = MagicMock()
    gapic.get_listing.return_value = _listing(bigquery_dataset=None, data_provider=None)
    info = AnalyticsHubClient(client=gapic).get_listing(LISTING)
    assert info is not None
    assert info.available_locations == ()
    assert info.data_provider is None


@pytest.mark.parametrize("error", [PermissionDenied("denied"), NotFound("missing")])
def test_get_listing_returns_none_on_api_error(error):
    gapic = MagicMock()
    gapic.get_listing.side_effect = error
    assert AnalyticsHubClient(client=gapic).get_listing(LISTING) is None


def test_get_listing_invalid_ref_skips_api():
    gapic = MagicMock()
    assert AnalyticsHubClient(client=gapic).get_listing("not-a-listing") is None
    gapic.get_listing.assert_not_called()


def test_find_subscription_matches_dataset_suffix_with_project_number():
    gapic = MagicMock()
    gapic.list_subscriptions.return_value = [
        _subscription("sub_other", "projects/222222222222/datasets/other", 1),
        _subscription(
            "sub_match",
            "projects/222222222222/datasets/sample_linked_dataset",
            ah.Subscription.State.STATE_STALE,
        ),
    ]
    client = AnalyticsHubClient(client=gapic)

    sub = client.find_subscription_for_dataset("consumer-proj", "US-EAST4", "sample_linked_dataset")

    assert gapic.list_subscriptions.call_args.kwargs["parent"] == (
        "projects/consumer-proj/locations/us-east4"
    )
    assert sub is not None
    assert sub.name == "sub_match"
    assert sub.state == SUBSCRIPTION_STATE_STALE
    assert sub.listing == LISTING
    # Duplicates across linked_dataset_map / linked_resources are collapsed.
    assert sub.linked_datasets == ("projects/222222222222/datasets/sample_linked_dataset",)


def test_find_subscription_returns_none_when_no_match():
    gapic = MagicMock()
    gapic.list_subscriptions.return_value = [
        _subscription("s", "projects/1/datasets/other", ah.Subscription.State.STATE_ACTIVE)
    ]
    assert AnalyticsHubClient(client=gapic).find_subscription_for_dataset("p", "us", "ds") is None


def test_find_subscription_propagates_api_errors():
    gapic = MagicMock()
    gapic.list_subscriptions.side_effect = PermissionDenied("denied")
    with pytest.raises(PermissionDenied):
        AnalyticsHubClient(client=gapic).find_subscription_for_dataset("p", "us", "ds")


def test_discover_prefers_subscription_listing_and_warns_on_mismatch(caplog):
    gapic = MagicMock()
    gapic.get_listing.return_value = _listing()
    client = AnalyticsHubClient(client=gapic)
    sub = client._to_subscription_info(
        _subscription("sub", "projects/1/datasets/ds", ah.Subscription.State.STATE_ACTIVE)
    )
    assert sub.state == SUBSCRIPTION_STATE_ACTIVE

    info = client.discover_listing_for_dataset(
        subscription=sub,
        explicit_listing_id="projects/other/locations/us/dataExchanges/x/listings/y",
    )

    assert info is not None and info.name == LISTING
    assert gapic.get_listing.call_args.kwargs["name"] == LISTING
    assert "does not match listing" in caplog.text


def test_discover_no_warning_when_explicit_matches_by_project_number(caplog):
    gapic = MagicMock()
    gapic.get_listing.return_value = _listing()
    client = AnalyticsHubClient(client=gapic)
    sub = client._to_subscription_info(
        _subscription("sub", "projects/1/datasets/ds", ah.Subscription.State.STATE_ACTIVE)
    )
    client.discover_listing_for_dataset(
        subscription=sub,
        explicit_listing_id="projects/my-proj/locations/us-east4/dataExchanges/ex/listings/list1",
    )
    assert "does not match listing" not in caplog.text


def test_discover_does_not_fall_back_when_subscription_listing_unreadable(caplog):
    gapic = MagicMock()
    gapic.get_listing.side_effect = PermissionDenied("denied")
    client = AnalyticsHubClient(client=gapic)
    sub = client._to_subscription_info(
        _subscription("sub", "projects/1/datasets/ds", ah.Subscription.State.STATE_ACTIVE)
    )

    info = client.discover_listing_for_dataset(
        subscription=sub,
        explicit_listing_id="projects/other/locations/us/dataExchanges/x/listings/stale",
        dataset_description="pageResource=other.us.x.stale2",
    )

    assert info is None
    # Only the subscription's listing is fetched; stale hints are never used.
    names = [c.kwargs["name"] for c in gapic.get_listing.call_args_list]
    assert names == [LISTING]
    assert "does not match listing" in caplog.text


def test_discover_falls_back_to_explicit_then_description():
    gapic = MagicMock()
    gapic.get_listing.side_effect = [PermissionDenied("denied"), _listing()]
    client = AnalyticsHubClient(client=gapic)
    desc = (
        "Trips dataset\n\nSource listing: [NYC TLC Trips]"
        "(/bigquery;cameo=analyticshub;pageName=listing-detail;pageResource=333333333333.us.ex.list1)"
    )

    info = client.discover_listing_for_dataset(
        explicit_listing_id="projects/p/locations/us/dataExchanges/ex/listings/denied",
        dataset_description=desc,
    )

    assert info is not None
    names = [c.kwargs["name"] for c in gapic.get_listing.call_args_list]
    assert names == [
        "projects/p/locations/us/dataExchanges/ex/listings/denied",
        "projects/333333333333/locations/us/dataExchanges/ex/listings/list1",
    ]


def test_discover_returns_none_without_hints():
    gapic = MagicMock()
    assert AnalyticsHubClient(client=gapic).discover_listing_for_dataset() is None
    gapic.get_listing.assert_not_called()
