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

"""Git URL parser and credential sanitization utilities."""

import enum
import re
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass


class GitProtocol(enum.StrEnum):
    SSH = "ssh"
    HTTPS = "https"
    HTTP = "http"
    FILE = "file"


@dataclass(frozen=True)
class ParsedGitUrl:
    raw_url: str
    protocol: GitProtocol
    host: str | None
    repo_name: str
    path: str
    redacted_url: str


class GitUrlParser:
    """Parses and sanitizes Git repository URLs."""

    # SCP-style: [user@]host:path/repo[.git]
    _SCP_PATTERN = re.compile(
        r"^(?:(?P<user>[a-zA-Z0-9._-]+)@)?(?P<host>[a-zA-Z0-9.-]+):(?P<path>.+?)(?:\.git)?$"
    )

    # General URL pattern for credentials in https/http/ssh URLs
    _URL_CREDS_PATTERN = re.compile(r"((?:https?|ssh)://)(?:[^@/\s]+@)")

    @classmethod
    def parse(cls, url: str) -> ParsedGitUrl:
        """Parses a Git URL and extracts metadata.

        Args:
            url: The Git URL to parse.

        Returns:
            ParsedGitUrl dataclass with protocol, host, repo_name, and redacted_url.

        Raises:
            ValueError: If the URL is empty or invalid.
        """
        stripped = url.strip()
        if not stripped:
            raise ValueError("Git repository URL cannot be empty.")

        # Handle file:// or local filesystem paths before SCP pattern so Windows
        # drive-letter paths (e.g., C:/repos/my_repo) are not misclassified as SSH host 'C'.
        if stripped.startswith("file://"):
            parsed = urllib.parse.urlparse(stripped)
            path = parsed.path
            repo_name = path.rstrip("/").split("/")[-1].removesuffix(".git")
            return ParsedGitUrl(
                raw_url=stripped,
                protocol=GitProtocol.FILE,
                host=None,
                repo_name=repo_name,
                path=path,
                redacted_url=stripped,
            )

        if stripped.startswith(("/", "./", "../")) or (
            len(stripped) > 2 and stripped[0].isalpha() and stripped[1] == ":"
        ):
            # Local filesystem path
            path = stripped
            repo_name = path.replace("\\", "/").rstrip("/").split("/")[-1].removesuffix(".git")
            return ParsedGitUrl(
                raw_url=stripped,
                protocol=GitProtocol.FILE,
                host=None,
                repo_name=repo_name,
                path=path,
                redacted_url=stripped,
            )

        # Check for SCP-style SSH (e.g., git@github.com:org/repo.git)
        # Note: Must not contain a scheme like "https://" or "file://"
        if "://" not in stripped and (match := cls._SCP_PATTERN.match(stripped)):
            host = match.group("host")
            path = match.group("path")
            repo_name = path.rstrip("/").split("/")[-1].removesuffix(".git")
            return ParsedGitUrl(
                raw_url=stripped,
                protocol=GitProtocol.SSH,
                host=host,
                repo_name=repo_name,
                path=path,
                redacted_url=stripped,  # SCP-style URLs typically don't contain embedded passwords
            )

        # Standard URL parsing (ssh://, https://, http://)
        parsed = urllib.parse.urlparse(stripped)
        scheme = parsed.scheme.lower()

        if scheme == "ssh":
            return cls._parse_standard_url(
                parsed=parsed,
                protocol=GitProtocol.SSH,
                stripped=stripped,
                redact_username_only=False,
            )

        if scheme in ("https", "http"):
            protocol = GitProtocol.HTTPS if scheme == "https" else GitProtocol.HTTP
            return cls._parse_standard_url(
                parsed=parsed,
                protocol=protocol,
                stripped=stripped,
                redact_username_only=True,
            )

        raise ValueError(
            f"Unsupported or unrecognized Git URL scheme '{scheme}'. "
            "Supported formats: git@host:repo.git, ssh://..., https://..., "
            "http://..., or local file paths."
        )

    @staticmethod
    def _parse_standard_url(
        parsed: urllib.parse.ParseResult,
        protocol: GitProtocol,
        stripped: str,
        redact_username_only: bool,
    ) -> ParsedGitUrl:
        """Constructs a ParsedGitUrl with redacted credentials from a standard URL."""
        host = parsed.hostname
        path = parsed.path.lstrip("/")
        repo_name = path.rstrip("/").split("/")[-1].removesuffix(".git")

        redacted = stripped
        if parsed.password:
            masked_userinfo = f"{parsed.username}:***" if parsed.username else "***"
            netloc = f"{masked_userinfo}@{parsed.hostname}"
            if parsed.port:
                netloc += f":{parsed.port}"
            redacted = urllib.parse.urlunparse(parsed._replace(netloc=netloc))
        elif redact_username_only and parsed.username:
            netloc = f"***@{parsed.hostname}"
            if parsed.port:
                netloc += f":{parsed.port}"
            redacted = urllib.parse.urlunparse(parsed._replace(netloc=netloc))

        return ParsedGitUrl(
            raw_url=stripped,
            protocol=protocol,
            host=host,
            repo_name=repo_name,
            path=path,
            redacted_url=redacted,
        )

    _TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"ya29\.[A-Za-z0-9._-]+"),
        re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]+"),
        re.compile(r"github_pat_[A-Za-z0-9_]+"),
        re.compile(r"glpat-[A-Za-z0-9_-]+"),
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
    )

    @classmethod
    def redact(cls, text: str, extra_secrets: Sequence[str] | None = None) -> str:
        """Sanitizes any embedded credentials, tokens, or keys in URLs or text strings.

        Args:
            text: Input string or URL to sanitize.
            extra_secrets: Optional sequence of explicit secret values to mask.

        Returns:
            Sanitized string with sensitive tokens and keys replaced by '***'.
        """
        if not text:
            return text
        # 1. Redact https://token@ or https://user:pass@
        sanitized = cls._URL_CREDS_PATTERN.sub(r"\1***@", text)

        # 2. Redact known token / private key formats
        for pattern in cls._TOKEN_PATTERNS:
            sanitized = pattern.sub("***", sanitized)

        # 3. Redact any explicit secret strings passed by caller.
        # Ignore strings shorter than 4 characters to avoid false-positive masking of short words.
        if extra_secrets:
            for secret in extra_secrets:
                if secret and len(secret.strip()) >= 4:
                    sanitized = sanitized.replace(secret.strip(), "***")

        return sanitized
