"""HTTP client using Chrome TLS impersonation (curl_cffi) with requests fallback."""

from __future__ import annotations

from typing import Any

import certifi
import requests

try:
    from curl_cffi import requests as _creq  # type: ignore

    CURL_CFFI_AVAILABLE = True
except ImportError:
    _creq = None
    CURL_CFFI_AVAILABLE = False


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: int = 15,
    allow_redirects: bool = True,
    stream: bool = False,
) -> Any:
    """Perform a GET request with Chrome TLS impersonation to avoid false 403 blocks."""
    ca_bundle = certifi.where()
    if CURL_CFFI_AVAILABLE and _creq is not None and not stream:
        try:
            clean_headers = (
                {k: v for k, v in headers.items() if k.lower() != "user-agent"}
                if headers and "Mozilla/" in headers.get("User-Agent", "")
                else headers
            )
            resp = _creq.get(
                url,
                headers=clean_headers,
                params=params,
                timeout=timeout,
                allow_redirects=allow_redirects,
                impersonate="chrome",
                verify=ca_bundle,
            )
            if resp.status_code not in (403, 429, 503):
                return resp
            return resp
        except Exception:
            pass

    return requests.get(
        url,
        headers=headers,
        params=params,
        timeout=timeout,
        allow_redirects=allow_redirects,
        stream=stream,
        verify=ca_bundle,
    )
