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

"""Client for Google Cloud BigLake Delta Sharing REST API.

This client intentionally uses REST (AuthorizedSession) rather than a generated
Python client: as of 2026-09 no Google Cloud Python package exposes the
``biglake.googleapis.com/deltasharing/v1alpha`` surface. Checked packages:
``google-cloud-biglake`` 0.5.1 (Iceberg REST catalog only) and
``google-cloud-bigquery-biglake`` 0.8.0 (Metastore v1/v1alpha1 only).
"""

import logging
from collections.abc import Mapping, Sequence
from typing import Any

import google.auth
import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession

from common.errors import CortexGcpError

logger = logging.getLogger(__name__)

BASE_URL = "https://biglake.googleapis.com/deltasharing/v1alpha"


def _parse_biglake_error(status_code: int, url: str, response_text: str) -> tuple[str, str]:
    """Parses BigLake API HTTP error responses into user-friendly messages and actionable hints."""
    msg = f"BigLake API HTTP error {status_code} for GET {url}: {response_text}"
    hint = "Verify BigLake IAM permissions (roles/biglake.viewer) and resource names."

    try:
        import json

        data = json.loads(response_text)
        err = data.get("error", {})
        err_msg = err.get("message", "")
        details = err.get("details", [])

        # Check for SERVICE_DISABLED
        service_disabled = False
        consumer_proj = None
        for d in details:
            if isinstance(d, dict) and d.get("reason") == "SERVICE_DISABLED":
                service_disabled = True
                meta = d.get("metadata", {})
                consumer_proj = meta.get("consumer", "").replace("projects/", "") or meta.get(
                    "containerInfo"
                )
                break

        if (
            service_disabled
            or "has not been used in project" in err_msg
            or "is disabled" in err_msg
        ):
            proj_hint = (
                f"in project '{consumer_proj}'" if consumer_proj else "in your quota project"
            )
            enable_proj = consumer_proj or "<PROJECT_ID>"
            msg = f"BigLake Delta Sharing API (biglake.googleapis.com) is disabled {proj_hint}."
            hint = (
                f"Enable the BigLake API in {enable_proj}:\n"
                f"  gcloud services enable biglake.googleapis.com --project={enable_proj}\n"
                "Or set your gcloud ADC quota project to the catalog host project:\n"
                "  gcloud auth application-default set-quota-project <CATALOG_PROJECT_ID>"
            )
            return msg, hint

        if status_code == 403:
            msg = f"Access denied (403 Forbidden) to BigLake Delta Sharing resource at {url}."
            hint = (
                "Verify that your account has 'roles/biglake.viewer' (or 'roles/biglake.admin')\n"
                "on the target GCP project and catalog."
            )
            return msg, hint

        if status_code == 404:
            msg = f"BigLake Delta Sharing resource not found (404 Not Found) at {url}."
            hint = (
                "Verify the catalogId, shareId, and location in config.yaml under "
                "data.modules.catalogs."
            )
            return msg, hint

    except Exception:
        pass

    return msg, hint


class BigLakeDeltaSharingClient:
    """Encapsulates BigLake Delta Sharing REST client interactions."""

    def __init__(self, session: requests.Session | None = None):
        """Initializes the client.

        Args:
            session: Optional pre-authenticated requests.Session. If None,
                a new session is created using google.auth.default().
        """
        self._custom_session = session
        self._sessions: dict[str, requests.Session] = {}

    def _get_session(self, project: str | None = None) -> requests.Session:
        """Gets or creates an AuthorizedSession with quota project set to the target project."""
        if self._custom_session is not None:
            return self._custom_session
        proj_key = project or "_default"
        if proj_key in self._sessions:
            return self._sessions[proj_key]

        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        if project and hasattr(credentials, "with_quota_project"):
            credentials = credentials.with_quota_project(project)
        session = AuthorizedSession(credentials)
        self._sessions[proj_key] = session
        return session

    @property
    def session(self) -> requests.Session:
        """Default authenticated requests.Session."""
        return self._get_session()

    def _paginate(
        self,
        url: str,
        result_keys: str | Sequence[str],
        params: Mapping[str, Any] | None = None,
        project: str | None = None,
    ) -> Sequence[Mapping[str, Any]]:
        """Handles GET requests, pagination loops, and exception translation.

        Args:
            url: The endpoint URL to fetch.
            result_keys: Expected JSON key(s) containing the results array (checked in order).
            params: Optional query parameters for the GET request.
            project: Optional target GCP project for quota project authorization.

        Returns:
            A list of mapping objects retrieved across all pagination pages.

        Raises:
            CortexGcpError: If an HTTP error occurs or communication fails.
        """
        results: list[Mapping[str, Any]] = []
        request_params = dict(params or {})
        keys_to_check = (result_keys,) if isinstance(result_keys, str) else tuple(result_keys)
        req_session = self._get_session(project)

        while True:
            try:
                response = req_session.get(url, params=request_params.copy())
                if response.status_code >= 400:
                    err_msg, err_hint = _parse_biglake_error(
                        response.status_code, url, response.text
                    )
                    logger.error("%s", err_msg)
                    raise CortexGcpError(err_msg, hint=err_hint)
                data = response.json()
            except (requests.RequestException, GoogleAuthError) as e:
                raise CortexGcpError(
                    f"Failed to communicate with BigLake Delta Sharing API at {url}: {e}",
                    hint="Check your network connectivity and Google Cloud credentials.",
                ) from e

            for key in keys_to_check:
                if key in data and isinstance(data[key], list):
                    results.extend(data[key])
                    break

            next_page_token = data.get("nextPageToken")
            if not next_page_token:
                break
            request_params["pageToken"] = next_page_token

        return results

    def list_schemas(self, project: str, catalog: str, share: str) -> Sequence[Mapping[str, Any]]:
        """Lists all schemas within a given share.

        Args:
            project: The target Google Cloud project ID.
            catalog: The identifier of the BigLake catalog resource.
            share: The identifier of the share within the catalog.

        Returns:
            A list of dictionary objects representing database schemas within the share.

        Raises:
            CortexGcpError: If an HTTP error occurs or communication fails.
        """
        url = f"{BASE_URL}/projects/{project}/catalogs/{catalog}/shares/{share}/schemas"
        logger.info("Listing BigLake schemas for share: %s in catalog: %s", share, catalog)
        return self._paginate(url, ("deltaSharingSchemas", "schemas"), project=project)

    def list_tables(
        self, project: str, catalog: str, share: str, schema_id: str
    ) -> Sequence[Mapping[str, Any]]:
        """Lists all tables within a given schema.

        Args:
            project: The target Google Cloud project ID.
            catalog: The identifier of the BigLake catalog resource.
            share: The identifier of the share within the catalog.
            schema_id: The identifier of the schema container within the share.

        Returns:
            A list of dictionary objects representing physical tables in the schema.

        Raises:
            CortexGcpError: If an HTTP error occurs or communication fails.
        """
        url = (
            f"{BASE_URL}/projects/{project}/catalogs/{catalog}/shares/{share}"
            f"/schemas/{schema_id}/tables"
        )
        logger.info("Listing BigLake tables for schema: %s in share: %s", schema_id, share)
        return self._paginate(url, ("deltaSharingTables", "tables"), project=project)
