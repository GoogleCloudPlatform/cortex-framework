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

"""Internal 7.0 legacy product builder deprecation shim (# cortex-legacy-7.0)."""

from typing import ClassVar

import pydantic

from common.builders.flat_product_builder import FlatProductBuilder
from common.schemas import table_settings_schema
from common.schemas.enums import MaterializationType


# cortex-legacy-7.0
class GenericProductBuilder(FlatProductBuilder):
    """Deprecated 7.0 compatibility shim resolving legacy aliases to 'flat_product'."""

    plugin_id: ClassVar[str | None] = None
    plugin_aliases: ClassVar[tuple[str, ...]] = ()
    legacy_aliases: ClassVar[tuple[str, ...]] = (
        "generic_product",
        "composite_product",
        "generic_composite_product",
    )
    legacy_replacement_id: ClassVar[str | None] = "flat_product"

    table_settings_schema: ClassVar[type[pydantic.BaseModel] | None] = (
        table_settings_schema.GenericProductTableSettings
    )

    # Full refresh by default during the 7.1 deprecation window: incremental
    # without uniqueKeys fails Dataform compilation (see dataform_includes/publish_config.js).
    default_materialization_type: ClassVar[MaterializationType | None] = MaterializationType.TABLE
