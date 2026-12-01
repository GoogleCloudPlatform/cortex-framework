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

import os
import re
from string import Template
from typing import Any, Final

from common.errors import CortexConfigError

# Deferred security DSL token (${ref(...)}) is resolved per-module
# by security_resolver rather than from OS environment variables at YAML load time.
_DEFERRED_DSL_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\$)(\$\{\s*ref(?=\s*\())")


class ConfigPreprocessor:
    """Preprocessing Service for Configuration Interpolation."""

    def __init__(self, context_overrides: dict[str, Any] | None = None):
        self.context = context_overrides or {}

    def _resolve_string(self, value: str) -> str:
        """Interpolates variables inside a string while preserving deferred security tokens."""
        combined = {**os.environ, **self.context}
        escaped_value = _DEFERRED_DSL_TOKEN_RE.sub(r"$\1", value)
        try:
            return Template(escaped_value).substitute(combined)
        except KeyError as e:
            missing_var = e.args[0]
            raise CortexConfigError(
                f"Unresolved configuration variable: {missing_var}",
                hint=(
                    f"Ensure the environment variable '{missing_var}' is set in your "
                    "shell or provided in the execution context."
                ),
            ) from e

    def process(self, data: Any) -> Any:
        # Recursively resolves variables in dictionaries and lists.
        if isinstance(data, str):
            return self._resolve_string(data)
        elif isinstance(data, dict):
            return {k: self.process(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [self.process(item) for item in data]
        return data
