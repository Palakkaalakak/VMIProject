"""Runtime backups via GitHub's Contents API; never uses the checkout or its Git credentials."""
from __future__ import annotations

import base64
import gzip
import json
import re
import time

import httpx

PREFIX = "backups/vmi/v1"
MAX_BYTES = 20 * 1024 * 1024


def pack(value) -> bytes:
    return gzip.compress(json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), mtime=0)


class WriteConflict(RuntimeError):
    pass


class GitHubError(RuntimeError):
    """A GitHub failure with a user-safe message (never an upstream body or token)."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class GitHub:
    def __init__(self, token: str, repo: str):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("A private GitHub repository in owner/name form is required")
        self.client = httpx.Client(base_url=f"https://api.github.com/repos/{repo}", timeout=12,
                                   headers={"Authorization": f"Bearer {token}",
                                            "X-GitHub-Api-Version": "2022-11-28"})
        self._verified = 0.0

    @staticmethod
    def _check_token_response(response, *, repository_lookup=False):
        status = response.status_code
        if status == 401:
            raise GitHubError(401, "ERROR: GitHub token invalid or expired. It may be mistyped or revoked. "
                                   "Paste a valid token in GitHub setup or Reconnect GitHub.")
        if status == 429 or (status == 403 and (
            response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers
        )):
            raise GitHubError(429, "GitHub is rate-limiting requests. Wait and try again.")
        if status == 403 or (repository_lookup and status == 404):
            raise GitHubError(403, "GitHub repository access denied. Check that the token includes "
                                   "Palakkaalakak/VMIProject with Contents: Read and write.")
        if status >= 500:
            raise GitHubError(503, "GitHub is temporarily unavailable. Try again later.")

    def _request(self, method, path, **kwargs):
        try:
            if time.monotonic() >= self._verified:
                info = self.client.get(str(self.client.base_url).rstrip("/"))
                self._check_token_response(info, repository_lookup=True)
                if not info.is_success or info.json().get("visibility") != "private":
                    raise GitHubError(403, "VMI requires access to the private VMIProject repository.")
                self._verified = time.monotonic() + 60
            response = self.client.request(method, f"contents/{PREFIX}/{path}", **kwargs)
        except httpx.RequestError as exc:
            raise GitHubError(503, "Could not reach GitHub. Check your connection and try again.") from exc
        self._check_token_response(response)
        if not response.is_success and response.status_code not in (404, 409, 422):
            raise RuntimeError(f"GitHub {method} failed ({response.status_code}); local data was retained")
        return response

    def entry(self, path: str) -> tuple[bytes, str] | None:
        """Read a small identity record and its exact revision together, for compare-and-swap."""
        response = self._request("GET", path, params={"ref": "main"}, headers={"Accept": "application/vnd.github+json"})
        if response.status_code == 404:
            return None
        if not response.is_success:
            raise RuntimeError(f"GitHub lookup failed ({response.status_code})")
        obj = response.json()
        return base64.b64decode(obj["content"]), obj["sha"]

    def files(self, folder: str) -> dict[str, str]:
        response = self._request("GET", folder, params={"ref": "main"})
        if response.status_code == 404:
            return {}
        if not response.is_success:
            raise RuntimeError(f"GitHub listing failed ({response.status_code})")
        return {f["name"]: f["sha"] for f in response.json() if f["type"] == "file"}

    def read(self, path: str) -> bytes:
        response = self._request("GET", path, params={"ref": "main"}, headers={"Accept": "application/vnd.github.raw+json"})
        if not response.is_success:
            raise RuntimeError("GitHub backup changed during sync; try again")
        return response.content

    def write(self, path: str, payload: bytes, sha: str | None) -> str:
        if len(payload) > MAX_BYTES:
            raise RuntimeError("Backup exceeds the 20 MiB upload limit")
        body = {"branch": "main", "message": "Update VMI runtime backup", "content": base64.b64encode(payload).decode()}
        if sha:
            body["sha"] = sha
        response = self._request("PUT", path, json=body)
        if response.status_code in (409, 422):
            raise WriteConflict("GitHub record changed. Refresh and try again.")
        if not response.is_success:
            raise RuntimeError("GitHub backup path is unavailable")
        return response.json()["content"]["sha"]


# Only provider data, not credentials, browser cookies, watchlists or account-derived analyses.
FUND_PREFIXES = ("fund:merged:", "ibportal:fund:", "ibportal:est:", "ibf:", "sec:fund:", "sa:",
                 "yf:stmts:", "yf:est:", "fv:", "zacks:", "fdic:")


class FundamentalSync:
    def __init__(self, github: GitHub):
        self.github = github
        self.remote_shas: dict[str, str] = {}
        self.digests: dict[str, bytes] = {}

    def sync(self):
        from hashlib import sha256
        from vmi.data.cache import get_cache

        cache = get_cache()
        remote = self.github.files("fundamentals")
        for name, sha in remote.items():
            if name != f"{name[:1]}.json.gz" or name[0] not in "0123456789abcdef":
                continue
            if self.remote_shas.get(name) != sha:
                data = self.github.read(f"fundamentals/{name}")
                cache.merge_rows(json.loads(gzip.decompress(data)), FUND_PREFIXES)
                self.remote_shas[name] = sha
                self.digests[name] = sha256(data).digest()
        buckets: dict[str, dict] = {}
        for key, row in cache.export_rows(FUND_PREFIXES).items():
            name = f"{sha256(key.encode()).hexdigest()[0]}.json.gz"
            buckets.setdefault(name, {})[key] = row
        for name, rows in buckets.items():
            payload = pack(rows)
            digest = sha256(payload).digest()
            if name in remote and digest == self.digests.get(name):
                continue
            self.remote_shas[name] = self.github.write(f"fundamentals/{name}", payload, remote.get(name))
            self.digests[name] = digest
