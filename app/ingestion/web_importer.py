import hashlib
import ipaddress
import os
import socket
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _PublicOnlyRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_public_web_page(
    url: str,
    destination_dir: Path,
    *,
    max_bytes: int,
    timeout_seconds: float = 15,
) -> tuple[Path, str]:
    """Download one public HTML page with DNS-level SSRF protection."""
    _validate_public_url(url)
    request = Request(url, headers={"User-Agent": "EnterpriseKnowledgeAgent/1.0"})
    opener = build_opener(_PublicOnlyRedirectHandler())
    with opener.open(request, timeout=timeout_seconds) as response:
        final_url = response.geturl()
        _validate_public_url(final_url)
        content_type = response.headers.get_content_type()
        if content_type not in {"text/html", "text/plain"}:
            raise ValueError(f"Unsupported website content type: {content_type}")
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise ValueError("Website content exceeds the configured upload limit.")

    destination_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(final_url.encode("utf-8")).hexdigest()[:12]
    path = destination_dir / f"website--{digest}.html"
    path.write_bytes(body)
    return path, final_url


def _validate_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public http:// and https:// URLs are supported.")
    if parsed.username or parsed.password:
        raise ValueError("Website URLs may not include credentials.")
    allowed_hosts = {
        host.strip().casefold()
        for host in os.getenv("WEBSITE_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    }
    local_demo = os.getenv("LOCAL_DEMO_MODE", "false").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not local_demo and not allowed_hosts:
        raise ValueError(
            "Set WEBSITE_ALLOWED_HOSTS before enabling website ingestion outside local demo mode."
        )
    if allowed_hosts and parsed.hostname.casefold() not in allowed_hosts:
        raise ValueError("The website hostname is not in WEBSITE_ALLOWED_HOSTS.")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
    except socket.gaierror as error:
        raise ValueError("The website hostname could not be resolved.") from error
    for address in addresses:
        if not ipaddress.ip_address(address[4][0]).is_global:
            raise ValueError("Private, loopback, and link-local website targets are blocked.")
