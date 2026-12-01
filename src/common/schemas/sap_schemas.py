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

"""SAP version and product table settings schemas."""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar

from common.schemas.table_settings_schema import (
    ProductTableItem,
    VersionedProductTableSettings,
)


class SapVersion(StrEnum):
    """Supported SAP ERP variant versions."""

    ECC = "ecc"
    S4 = "s4"


class SapProductTableSettings(VersionedProductTableSettings):
    """Versioned product table settings restricted to 'common', 'ecc', and 's4' sections."""

    _allowed_sections: ClassVar[frozenset[str] | None] = frozenset(
        {"common", *(v.value for v in SapVersion)}
    )

    @property
    def ecc(self) -> dict[str, ProductTableItem]:
        """Returns the 'ecc' section mapping."""
        return self.root.get("ecc", {})

    @property
    def s4(self) -> dict[str, ProductTableItem]:
        """Returns the 's4' section mapping."""
        return self.root.get("s4", {})
