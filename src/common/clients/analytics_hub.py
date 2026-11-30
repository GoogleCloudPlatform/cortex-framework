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

"""Client for Google Cloud Analytics Hub (BigQuery sharing) API.

Wraps ``google.cloud.bigquery_analyticshub_v1`` and exposes small, proto-free
dataclasses so callers never deal with proto-plus enums (which are ``IntEnum``
values) or ``to_dict()`` flag defaults (snake_case keys, integer enums).
"""

import dataclasses
import logging
import re
from collections.abc import Iterable
from typing import Any

from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery_analyticshub_v1 as ah

logger = logging.getLogger(__name__)

ANALYTICS_HUB_URL_PREFIX = "https://analyticshub.googleapis.com/v1/"
API_TIMEOUT_SECONDS = 30.0

# Subscription.State names (google.cloud.bigquery_analyticshub_v1.Subscription.State).
SUBSCRIPTION_STATE_ACTIVE = "STATE_ACTIVE"
SUBSCRIPTION_STATE_STALE = "STATE_STALE"
SUBSCRIPTION_STATE_INACTIVE = "STATE_INACTIVE"

# Listing.BigQueryDatasetSource.Replica.ReplicaState name for a usable replica.
REPLICA_STATE_READY = "READY_TO_USE"

_CATEGORY_PREFIX = "CATEGORY_"


@dataclasses.dataclass(frozen=True)
class ListingInfo:
    """Normalized view of an Analytics Hub listing.

    Attributes:
        name: Listing resource name
            (projects/{p}/locations/{l}/dataExchanges/{e}/listings/{id}).
        display_name: Human-readable listing name.
        description: Listing description (markdown).
        documentation: Listing documentation (markdown or URL).
        primary_contact: Listing primary contact.
        data_provider: Data provider name.
        publisher: Publisher name.
        categories: Lower-case category names without the 'CATEGORY_' prefix.
        state: Listing state name (e.g. 'ACTIVE').
        source_dataset: Shared source dataset (projects/{number}/datasets/{id}).
        available_locations: Lower-case locations of READY_TO_USE replicas of the
            shared dataset. Empty means the regions are unknown.
    """

    name: str
    display_name: str | None = None
    description: str | None = None
    documentation: str | None = None
    primary_contact: str | None = None
    data_provider: str | None = None
    publisher: str | None = None
    categories: tuple[str, ...] = ()
    state: str | None = None
    source_dataset: str | None = None
    available_locations: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class SubscriptionInfo:
    """Normalized view of an Analytics Hub subscription.

    Attributes:
        name: Subscription resource name.
        state: Subscription state name (e.g. 'STATE_ACTIVE', 'STATE_STALE').
        listing: Listing resource name the subscription was created for, if any.
        linked_datasets: Linked dataset resource names
            (projects/{number}/datasets/{id}).
    """

    name: str
    state: str
    listing: str | None
    linked_datasets: tuple[str, ...]


def _enum_name(value: Any) -> str:
    """Returns the enum member name, tolerating unknown integer values."""
    return getattr(value, "name", str(value))


def _listing_path_without_project(listing_path: str) -> str:
    """Drops the 'projects/{p}/' prefix so project IDs and numbers compare equal."""
    parts = listing_path.split("/", 2)
    return parts[2] if len(parts) == 3 and parts[0] == "projects" else listing_path


class AnalyticsHubClient:
    """Encapsulates Analytics Hub client interactions."""

    def __init__(self, client: ah.AnalyticsHubServiceClient | None = None) -> None:
        """Initializes the client.

        Args:
            client: Optional pre-authenticated AnalyticsHubServiceClient. If None,
                a client is created lazily on first use with default credentials.
        """
        self._client = client

    @property
    def client(self) -> ah.AnalyticsHubServiceClient:
        """Lazy-loaded AnalyticsHubServiceClient."""
        if self._client is None:
            self._client = ah.AnalyticsHubServiceClient()
        return self._client

    @staticmethod
    def normalize_listing_path(listing_ref: str) -> str:
        """Normalizes various listing references into a standard GCP resource path.

        Handles:
        - Full URL: https://analyticshub.googleapis.com/v1/projects/.../listings/...
        - Resource path: projects/.../locations/.../dataExchanges/.../listings/...
        - Cameo UI format: <project>.<location>.<data_exchange>.<listing_id>

        Args:
            listing_ref: Raw listing reference string.

        Returns:
            Canonical resource path:
            projects/{project}/locations/{location}/dataExchanges/{exchange}/listings/{listing}
        """
        clean = listing_ref.strip()
        if clean.startswith(ANALYTICS_HUB_URL_PREFIX):
            return clean.removeprefix(ANALYTICS_HUB_URL_PREFIX).strip("/")

        # Check cameo dot-separated format (4 parts: project.location.exchange.listing)
        if clean.count(".") == 3 and not clean.startswith("projects/"):
            parts = clean.split(".")
            if len(parts) == 4:
                return (
                    f"projects/{parts[0]}/locations/{parts[1]}/"
                    f"dataExchanges/{parts[2]}/listings/{parts[3]}"
                )

        return clean.strip("/")

    @staticmethod
    def same_listing(listing_a: str, listing_b: str) -> bool:
        """Compares two listing references, ignoring project ID vs. number differences.

        Args:
            listing_a: First listing reference (any supported format).
            listing_b: Second listing reference (any supported format).

        Returns:
            True if both refer to the same location, data exchange and listing.
        """
        norm_a = AnalyticsHubClient.normalize_listing_path(listing_a)
        norm_b = AnalyticsHubClient.normalize_listing_path(listing_b)
        return (
            _listing_path_without_project(norm_a).lower()
            == _listing_path_without_project(norm_b).lower()
        )

    @staticmethod
    def _to_listing_info(listing: ah.Listing) -> ListingInfo:
        """Converts a Listing proto into a ListingInfo."""
        categories: list[str] = []
        for category in listing.categories:
            cat_name = _enum_name(category)
            if cat_name.startswith(_CATEGORY_PREFIX):
                cat_name = cat_name[len(_CATEGORY_PREFIX) :]
            categories.append(cat_name.lower())

        bq_source = getattr(listing, "bigquery_dataset", None)
        locations = (
            tuple(
                replica.location.lower()
                for replica in getattr(bq_source, "effective_replicas", ())
                if getattr(replica, "location", None)
                and _enum_name(getattr(replica, "replica_state", None)) == REPLICA_STATE_READY
            )
            if bq_source
            else ()
        )

        data_prov = getattr(listing, "data_provider", None)
        pub = getattr(listing, "publisher", None)

        return ListingInfo(
            name=listing.name,
            display_name=listing.display_name or None,
            description=listing.description or None,
            documentation=listing.documentation or None,
            primary_contact=listing.primary_contact or None,
            data_provider=getattr(data_prov, "name", None) or None,
            publisher=getattr(pub, "name", None) or None,
            categories=tuple(categories),
            state=_enum_name(listing.state),
            source_dataset=(getattr(bq_source, "dataset", None) or None) if bq_source else None,
            available_locations=locations,
        )

    @staticmethod
    def _to_subscription_info(subscription: ah.Subscription) -> SubscriptionInfo:
        """Converts a Subscription proto into a SubscriptionInfo."""
        linked: list[str] = []
        resources: Iterable[Any] = list(subscription.linked_dataset_map.values()) + list(
            subscription.linked_resources
        )
        for resource in resources:
            linked_dataset = resource.linked_dataset
            if linked_dataset and linked_dataset not in linked:
                linked.append(linked_dataset)

        return SubscriptionInfo(
            name=subscription.name,
            state=_enum_name(subscription.state),
            listing=subscription.listing or None,
            linked_datasets=tuple(linked),
        )

    def get_listing(self, listing_ref: str) -> ListingInfo | None:
        """Fetches listing metadata from Analytics Hub.

        Args:
            listing_ref: Resource path, URL, or cameo dot-separated listing identifier.

        Returns:
            The listing, or None if the reference is invalid, the listing is not
            accessible (e.g. 403/404), or the API call fails.
        """
        normalized_path = self.normalize_listing_path(listing_ref)
        if not normalized_path.startswith("projects/"):
            logger.debug("Invalid Analytics Hub listing path: %s", listing_ref)
            return None

        try:
            listing = self.client.get_listing(name=normalized_path, timeout=API_TIMEOUT_SECONDS)
        except (GoogleAPICallError, GoogleAuthError) as e:
            logger.info("Could not fetch Analytics Hub listing '%s': %s", normalized_path, e)
            return None
        return self._to_listing_info(listing)

    def find_subscription_for_dataset(
        self, project_id: str, location: str, dataset_id: str
    ) -> SubscriptionInfo | None:
        """Finds the subscription that created a given linked dataset.

        Subscriptions report linked datasets as projects/{PROJECT_NUMBER}/datasets/{id},
        so matching is done on the '/datasets/{dataset_id}' suffix within the
        subscriber project's subscriptions for the dataset location.

        Args:
            project_id: Subscriber project ID that holds the linked dataset.
            location: BigQuery location of the linked dataset (e.g. 'US', 'us-east4').
            dataset_id: Linked dataset ID.

        Returns:
            The matching subscription, or None if no subscription links the dataset.

        Raises:
            GoogleAPICallError: If listing subscriptions fails (e.g. permission denied).
            GoogleAuthError: If credentials cannot be obtained.
        """
        parent = f"projects/{project_id}/locations/{location.lower()}"
        suffix = f"/datasets/{dataset_id}"
        for subscription in self.client.list_subscriptions(
            parent=parent, timeout=API_TIMEOUT_SECONDS
        ):
            info = self._to_subscription_info(subscription)
            if any(linked.endswith(suffix) for linked in info.linked_datasets):
                return info
        return None

    def discover_listing_for_dataset(
        self,
        subscription: SubscriptionInfo | None = None,
        explicit_listing_id: str | None = None,
        dataset_description: str | None = None,
    ) -> ListingInfo | None:
        """Discovers the Analytics Hub listing a linked dataset originates from.

        Precedence: subscription.listing > explicit listing ID > listing reference
        parsed from the dataset description.

        When the subscription identifies a listing, that listing is authoritative:
        if it cannot be fetched (e.g. 403/404), None is returned instead of falling
        back to the other hints. Those either point at the same resource (same
        outcome) or at a different listing the dataset is not linked to, whose
        metadata (e.g. available regions) would be wrong. If the explicit listing ID
        does not match the subscription's listing, a warning is logged.

        Args:
            subscription: Subscription that created the linked dataset, if known.
            explicit_listing_id: Listing ID configured in config.yaml, if any.
            dataset_description: BigQuery dataset description (may contain a cameo link).

        Returns:
            The listing, or None if none could be discovered or fetched.
        """
        if subscription and subscription.listing:
            if explicit_listing_id and not self.same_listing(
                explicit_listing_id, subscription.listing
            ):
                logger.warning(
                    "Configured Analytics Hub listingId '%s' does not match listing '%s' "
                    "of subscription '%s'; using the subscription's listing.",
                    explicit_listing_id,
                    subscription.listing,
                    subscription.name,
                )
            return self.get_listing(subscription.listing)

        if explicit_listing_id:
            listing = self.get_listing(explicit_listing_id)
            if listing:
                return listing

        if dataset_description:
            # Cameo pattern: pageResource=<project>.<location>.<exchange>.<listing>
            match = re.search(r"pageResource=([a-zA-Z0-9_\-\.]+)", dataset_description)
            if match:
                listing = self.get_listing(match.group(1))
                if listing:
                    return listing

            url_match = re.search(
                r"projects/[^/]+/locations/[^/]+/dataExchanges/[^/]+/listings/[a-zA-Z0-9_\-]+",
                dataset_description,
            )
            if url_match:
                listing = self.get_listing(url_match.group(0))
                if listing:
                    return listing

        return None
