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

"""Domain rules for BigQuery table clustering that need the column's type.

Rules that hold whatever the columns' types (at most four columns, each listed once) are
enforced by ``ClusterDetails`` itself when table settings are loaded.
"""

from __future__ import annotations

import re

from common.errors import CortexConfigError

# Column types BigQuery rejects in CLUSTER BY, under the names INFORMATION_SCHEMA and the
# BigQuery API use. Any other type is left to BigQuery.
_UNCLUSTERABLE_COLUMN_TYPES = frozenset(
    {"FLOAT64", "FLOAT", "BYTES", "JSON", "TIME", "INTERVAL", "STRUCT", "RECORD", "ARRAY"}
)
_TYPE_PARAMETERS = re.compile(r"[<(]")


def validate_cluster_column_type(column: str, column_type: str, target_name: str) -> None:
    """Rejects a cluster column of a type BigQuery cannot cluster by."""
    base_type = _TYPE_PARAMETERS.split(column_type, maxsplit=1)[0].strip().upper()
    if base_type in _UNCLUSTERABLE_COLUMN_TYPES:
        raise CortexConfigError(
            f"Cluster column '{column}' ({column_type}) of table '{target_name}' has a type "
            "BigQuery cannot cluster by.",
            hint=(
                "BigQuery clusters by STRING, INT64, NUMERIC, BIGNUMERIC, BOOL, DATE, DATETIME, "
                "TIMESTAMP, GEOGRAPHY and RANGE columns. Remove the column from 'clusterDetails' "
                f"of '{target_name}' in the table settings."
            ),
        )


__all__ = ("validate_cluster_column_type",)
