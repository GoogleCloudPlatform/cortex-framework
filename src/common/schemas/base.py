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

"""Shared Pydantic base models and string constraint types across Cortex schemas."""

from typing import Annotated, Any

import pydantic
from pydantic import BeforeValidator, StringConstraints, alias_generators

NonEmptyString = Annotated[str, StringConstraints(min_length=1)]
StrippedNonEmptyString = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


def _empty_to_none(v: Any) -> Any:
    """Converts empty or whitespace-only string values to None."""
    if isinstance(v, str) and not v.strip():
        return None
    return v


OptionalNonEmptyString = Annotated[str | None, BeforeValidator(_empty_to_none)]
OptionalStrippedString = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True)] | None,
    BeforeValidator(_empty_to_none),
]


class StrictCamelBaseModel(pydantic.BaseModel):
    """Strict camelCase Pydantic base model rejecting unknown or snake_case keys."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=False,
    )


__all__ = [
    "NonEmptyString",
    "OptionalNonEmptyString",
    "OptionalStrippedString",
    "StrictCamelBaseModel",
    "StrippedNonEmptyString",
    "_empty_to_none",
]
