import base64
import binascii
import io
import time
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx
import jwt

from app.config import settings

GITHUB_API = "https://api.github.com"
GITHUB_API_VERSION = "2026-03-10"
GITHUB_TOKEN_PERMISSIONS = {"contents": "read"}
MAX_SOURCE_BYTES = 1_000_000
MAX_WORKFLOW_LOG_BYTES = 1_000_000
MAX_COMPRESSED_LOG_BYTES = 8_000_000


class GitHubAPIError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        retry_after: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after
        super().__init__(message)


class GitHubClient:
    """Read-only GitHub App client; installation tokens are scoped to one repository."""

    def __init__(
        self,
        app_id: str | None = None,
        installation_id: int | None = None,
        private_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id = app_id or settings.github_app_id
        self.installation_id = installation_id or settings.github_installation_id
        self.private_key = private_key
        if self.private_key is None and settings.github_app_private_key is not None:
            self.private_key = settings.github_app_private_key.get_secret_value()
        if self.private_key:
            self.private_key = self.private_key.replace("\\n", "\n").strip()
        self.transport = transport
        self._token_cache: dict[str, tuple[str, float]] = {}
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0),
            follow_redirects=False,
            transport=self.transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    def _ensure_configured(self) -> None:
        if not self.app_id or not self.installation_id or not self.private_key:
            raise GitHubAPIError(
                503,
                "github_not_configured",
                "GitHub App integration is not configured",
            )

    def _create_app_jwt(self) -> str:
        self._ensure_configured()
        now = datetime.now(timezone.utc)
        try:
            return jwt.encode(
                {
                    "iat": now - timedelta(seconds=60),
                    "exp": now + timedelta(minutes=8),
                    "iss": self.app_id,
                },
                self.private_key,
                algorithm="RS256",
            )
        except (jwt.PyJWTError, ValueError, TypeError):
            raise GitHubAPIError(
                503,
                "github_authentication_failed",
                "GitHub App credentials could not be used",
            ) from None

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "autofix-ops",
        }

    async def _send(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        allow_redirect: bool = False,
    ) -> httpx.Response:
        try:
            response = await self._http.request(
                method, url, headers=headers, json=json_body, params=params
            )
        except httpx.TimeoutException:
            raise GitHubAPIError(
                503, "github_timeout", "GitHub did not respond in time"
            ) from None
        except httpx.RequestError:
            raise GitHubAPIError(
                503, "github_unavailable", "GitHub is temporarily unavailable"
            ) from None

        retry_after = response.headers.get("Retry-After")
        remaining = response.headers.get("X-RateLimit-Remaining")
        if response.status_code == 429 or (
            response.status_code == 403 and (remaining == "0" or retry_after is not None)
        ):
            if retry_after is None:
                reset = response.headers.get("X-RateLimit-Reset")
                if reset and reset.isdigit():
                    retry_after = str(max(1, int(reset) - int(time.time())))
            raise GitHubAPIError(
                429,
                "github_rate_limited",
                "GitHub rate limit reached; retry later",
                retry_after,
            )
        if allow_redirect and response.status_code in {301, 302, 303, 307, 308}:
            return response
        if response.status_code in {404, 422}:
            raise GitHubAPIError(
                404,
                "github_resource_unavailable",
                "GitHub repository or resource is unavailable",
            )
        if response.status_code == 401:
            raise GitHubAPIError(
                502,
                "github_authentication_failed",
                "GitHub rejected the configured App credentials",
            )
        if response.status_code == 403:
            raise GitHubAPIError(
                403,
                "github_permission_denied",
                "GitHub App lacks permission to read this repository",
            )
        if response.status_code >= 500:
            raise GitHubAPIError(
                503, "github_unavailable", "GitHub is temporarily unavailable"
            )
        if not response.is_success:
            raise GitHubAPIError(
                502, "github_unexpected_response", "GitHub returned an unexpected response"
            )
        return response

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            raise GitHubAPIError(
                502, "github_invalid_response", "GitHub returned an invalid response"
            ) from None

    async def _installation_token(
        self, owner: str, name: str, permissions: dict[str, str] | None = None
    ) -> str:
        self._ensure_configured()
        repository = f"{owner}/{name}"
        requested_permissions = permissions or GITHUB_TOKEN_PERMISSIONS
        cache_key = f"{repository.casefold()}|{sorted(requested_permissions.items())}"
        cached = self._token_cache.get(cache_key)
        if cached and cached[1] > time.monotonic() + 60:
            return cached[0]

        response = await self._send(
            "POST",
            f"{GITHUB_API}/app/installations/{self.installation_id}/access_tokens",
            self._headers(self._create_app_jwt()),
            json_body={
                "repositories": [repository],
                "permissions": requested_permissions,
            },
        )
        payload = self._json(response)
        token = payload.get("token") if isinstance(payload, dict) else None
        expires_at = payload.get("expires_at") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not isinstance(expires_at, str):
            raise GitHubAPIError(
                502,
                "github_invalid_response",
                "GitHub returned an invalid installation token response",
            )
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            raise GitHubAPIError(
                502,
                "github_invalid_response",
                "GitHub returned an invalid installation token expiry",
            ) from None
        lifetime = max(0, (expiry - datetime.now(timezone.utc)).total_seconds())
        self._token_cache[cache_key] = (token, time.monotonic() + lifetime)
        return token

    async def _repository_get(
        self,
        owner: str,
        name: str,
        endpoint: str = "",
        params: dict[str, Any] | None = None,
    ) -> Any:
        token = await self._installation_token(owner, name)
        response = await self._send(
            "GET",
            f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(name, safe='')}{endpoint}",
            self._headers(token),
            params=params,
        )
        return self._json(response)

    async def get_repository(self, owner: str, name: str) -> dict[str, Any]:
        payload = await self._repository_get(owner, name)
        if not isinstance(payload, dict):
            raise GitHubAPIError(
                502, "github_invalid_response", "GitHub returned invalid repository metadata"
            )
        return payload

    async def get_branches(
        self, owner: str, name: str, per_page: int = 30, page: int = 1
    ) -> list[dict[str, Any]]:
        payload = await self._repository_get(
            owner, name, "/branches", {"per_page": per_page, "page": page}
        )
        if not isinstance(payload, list):
            raise GitHubAPIError(
                502, "github_invalid_response", "GitHub returned invalid branch data"
            )
        return payload

    async def get_commits(
        self, owner: str, name: str, branch: str, per_page: int = 30, page: int = 1
    ) -> list[dict[str, Any]]:
        payload = await self._repository_get(
            owner,
            name,
            "/commits",
            {"sha": branch, "per_page": per_page, "page": page},
        )
        if not isinstance(payload, list):
            raise GitHubAPIError(
                502, "github_invalid_response", "GitHub returned invalid commit data"
            )
        return payload

    async def get_source_file(
        self, owner: str, name: str, path: str, ref: str | None = None
    ) -> dict[str, Any]:
        encoded_path = quote(path, safe="/")
        payload = await self._repository_get(
            owner,
            name,
            f"/contents/{encoded_path}",
            {"ref": ref} if ref else None,
        )
        if not isinstance(payload, dict) or payload.get("type") != "file":
            raise GitHubAPIError(
                400, "github_not_a_file", "The requested repository path is not a file"
            )
        size = payload.get("size")
        if not isinstance(size, int) or size < 0:
            raise GitHubAPIError(
                502, "github_invalid_response", "GitHub returned invalid file metadata"
            )
        if size > MAX_SOURCE_BYTES:
            raise GitHubAPIError(
                413, "source_file_too_large", "Source files over 1 MB are not available"
            )
        if payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str):
            raise GitHubAPIError(
                415, "unsupported_source_encoding", "The requested file is not a supported text file"
            )
        try:
            content = base64.b64decode(payload["content"], validate=False).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            raise GitHubAPIError(
                415, "unsupported_source_encoding", "The requested file is not UTF-8 text"
            ) from None
        return {
            "path": payload.get("path", path),
            "sha": payload.get("sha", ""),
            "size": size,
            "encoding": "utf-8",
            "content": content,
        }

    async def get_workflow_logs(
        self, owner: str, name: str, run_id: int
    ) -> str:
        token = await self._installation_token(
            owner, name, permissions={"actions": "read"}
        )
        response = await self._send(
            "GET",
            f"{GITHUB_API}/repos/{quote(owner, safe='')}/{quote(name, safe='')}/actions/runs/{run_id}/logs",
            self._headers(token),
            allow_redirect=True,
        )
        if response.status_code != 302:
            raise GitHubAPIError(
                502, "github_invalid_log_response", "GitHub returned an invalid workflow log response"
            )
        location = response.headers.get("Location")
        if not location:
            raise GitHubAPIError(
                502, "github_invalid_log_response", "GitHub omitted the workflow log location"
            )
        parsed = httpx.URL(location)
        host = parsed.host or ""
        if parsed.scheme != "https" or not (
            host.endswith(".blob.core.windows.net")
            or host.endswith(".actions.githubusercontent.com")
            or host.endswith(".githubusercontent.com")
        ):
            raise GitHubAPIError(
                502, "github_invalid_log_location", "GitHub returned an unsupported log location"
            )

        compressed = bytearray()
        try:
            async with self._http.stream("GET", location) as download:
                if not download.is_success:
                    raise GitHubAPIError(
                        503, "github_log_download_failed", "Workflow logs are temporarily unavailable"
                    )
                async for chunk in download.aiter_bytes():
                    if len(compressed) + len(chunk) > MAX_COMPRESSED_LOG_BYTES:
                        raise GitHubAPIError(
                            413, "workflow_log_archive_too_large", "Workflow log archive exceeds the size limit"
                        )
                    compressed.extend(chunk)
        except httpx.TimeoutException:
            raise GitHubAPIError(
                503, "github_timeout", "GitHub did not respond in time"
            ) from None
        except httpx.RequestError:
            raise GitHubAPIError(
                503, "github_log_download_failed", "Workflow logs are temporarily unavailable"
            ) from None

        try:
            text_parts: list[str] = []
            remaining = MAX_WORKFLOW_LOG_BYTES
            with zipfile.ZipFile(io.BytesIO(compressed)) as archive:
                for info in archive.infolist():
                    if info.is_dir() or remaining <= 0:
                        continue
                    with archive.open(info) as log_file:
                        data = log_file.read(remaining + 1)
                    truncated = len(data) > remaining
                    data = data[:remaining]
                    remaining -= len(data)
                    text_parts.append(data.decode("utf-8", errors="replace"))
                    if truncated:
                        break
            return "\n".join(text_parts)
        except (OSError, zipfile.BadZipFile, RuntimeError):
            raise GitHubAPIError(
                502, "github_invalid_log_archive", "GitHub returned an invalid workflow log archive"
            ) from None
