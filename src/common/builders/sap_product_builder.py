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

"""SAP versioned Data Product builder plugin."""

from __future__ import annotations

from typing import ClassVar

import pydantic

from common.builders.versioned_product_builder import VersionedProductBuilder
from common.schemas.sap_schemas import SapProductTableSettings


class SapProductBuilder(VersionedProductBuilder):
    """Versioned product builder for SAP ECC / S/4HANA data products."""

    plugin_id: ClassVar[str | None] = "sap_product"
    variant_domain: ClassVar[str | None] = "sap"
    table_settings_schema: ClassVar[type[pydantic.BaseModel] | None] = SapProductTableSettings
