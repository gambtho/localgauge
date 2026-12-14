"""Hardened standard-library HTTP helpers for benchmark endpoints."""

import ipaddress
import json
from typing import Any
from urllib.error import URLError
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


def root_url(base_url: str, path: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    root_path = parsed.path.removesuffix("/v1")
    return urlunsplit((parsed.scheme, parsed.netloc, root_path.rstrip("/") + path, "", ""))


def model_url(base_url: str, path: str, model: str | None) -> str:
    """Add llama-server router mode's per-model selector to a root_url path."""
    url = root_url(base_url, path)
    if model:
        url += ("&" if "?" in url else "?") + "model=" + quote(model, safe="")
    return url


def validate_api_key(api_key: str | None) -> str | None:
    """Reject header control characters without including the key in an error."""
    if api_key is None:
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in api_key):
        raise ValueError("API key contains invalid control characters")
    return api_key


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("invalid URL port") from error
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80 if parsed.scheme.lower() == "http" else None
    return parsed.scheme.lower(), parsed.hostname, port


def same_origin(first: str, second: str) -> bool:
    """Return whether two URLs share scheme, host and port (default ports filled in)."""
    return _origin(first) == _origin(second)


def validate_endpoint_transport(url: str, api_key: str | None) -> None:
    """Reject plaintext credentials outside loopback addresses."""
    if not api_key:
        return
    parsed = urlsplit(url)
    if parsed.scheme.lower() == "https":
        return
    if parsed.scheme.lower() != "http":
        raise ValueError("authenticated benchmark endpoint must use http or https")
    try:
        hostname = parsed.hostname
        address = ipaddress.ip_address(hostname) if hostname else None
    except ValueError:
        address = None
    if hostname != "localhost" and (address is None or not address.is_loopback):
        raise ValueError("API keys require HTTPS for non-loopback benchmark endpoints")


class SameOriginRedirectHandler(HTTPRedirectHandler):
    """Follow redirects only within the request's original origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        destination = urljoin(req.full_url, newurl)
        if _origin(req.full_url) != _origin(destination):
            fp.close()
            raise URLError("cross-origin redirect blocked")
        return super().redirect_request(req, fp, code, msg, headers, destination)


def _loopback_url(url: str) -> bool:
    hostname = urlsplit(url).hostname
    if hostname == "localhost":
        return True
    try:
        return bool(hostname and ipaddress.ip_address(hostname).is_loopback)
    except ValueError:
        return False


def open_url(request: Request, *, timeout: int):
    """Open a request without forwarding credentials over unsafe transport."""
    api_key = request.get_header("Authorization")
    validate_endpoint_transport(request.full_url, api_key)
    handlers = [SameOriginRedirectHandler()]
    if api_key and _loopback_url(request.full_url):
        handlers.insert(0, ProxyHandler({}))
    return build_opener(*handlers).open(request, timeout=timeout)


def get_json(url: str, *, timeout: int = 10, api_key: str | None = None) -> dict[str, Any]:
    """GET JSON from an endpoint without forwarding credentials cross-origin."""
    headers = {"Accept": "application/json"}
    if key := validate_api_key(api_key):
        headers["Authorization"] = f"Bearer {key}"
    with open_url(Request(url, headers=headers), timeout=timeout) as response:
        return json.load(response)
