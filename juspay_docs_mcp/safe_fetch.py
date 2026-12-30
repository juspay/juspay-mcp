# Copyright 2025 Juspay
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at https://www.apache.org/licenses/LICENSE-2.0.txt

"""Outbound GETs for the docs server: allowed hosts only, with a size limit.

Every URL, including each redirect target, must be HTTPS on a Juspay docs
domain and resolve to public IP addresses. Response bodies are read in chunks
and abandoned once they pass MAX_RESPONSE_BYTES.
"""

import asyncio
import contextlib
import ipaddress
import socket
from typing import AsyncIterator
from urllib.parse import urljoin, urlparse

import httpx

MAX_RESPONSE_BYTES = 10 * 1024 * 1024
_MAX_REDIRECTS = 5

_ALLOWED_SUFFIXES = (".juspay.io", ".juspay.in")
_ALLOWED_EXACT = frozenset({"juspay.io", "juspay.in", "dth95m2xtyv8v.cloudfront.net"})
_ALLOWED_SCHEMES = frozenset({"https"})
ALLOWED_DOMAINS_DISPLAY = "*.juspay.io, *.juspay.in, dth95m2xtyv8v.cloudfront.net"


class FetchError(httpx.HTTPError):
    """A fetch refused by this module's rules."""


def url_allowed(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    # hostname is lowercased and strips the port.
    host = parsed.hostname or ""
    if host in _ALLOWED_EXACT:
        return True
    return any(host.endswith(s) for s in _ALLOWED_SUFFIXES)


async def resolves_to_public_ip(url: str) -> bool:
    """True only if every address the host resolves to is a public IP.

    Blocks loopback, private, link-local (e.g. 169.254.169.254 cloud metadata),
    multicast, reserved and unspecified addresses.
    """
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return True


@contextlib.asynccontextmanager
async def open_allowed(client: httpx.AsyncClient, url: str, **kwargs):
    """Stream a GET, following redirects by hand so each hop is checked."""
    for _ in range(_MAX_REDIRECTS + 1):
        if not url_allowed(url) or not await resolves_to_public_ip(url):
            raise FetchError("URL not allowed.")
        async with client.stream("GET", url, follow_redirects=False, **kwargs) as response:
            if response.is_redirect and response.headers.get("location"):
                url = urljoin(url, response.headers["location"])
                continue
            response.raise_for_status()
            yield response
            return
    raise FetchError("too many redirects.")


async def _iter_capped(response: httpx.Response) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise FetchError("response is too large.")
        yield chunk


async def iter_lines(response: httpx.Response) -> AsyncIterator[str]:
    """Lines of a UTF-8 body. The limit also covers a line that never ends."""
    buffer = bytearray()
    async for chunk in _iter_capped(response):
        buffer += chunk
        if b"\n" not in chunk:
            continue
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            yield line.rstrip(b"\r").decode("utf-8", errors="replace")
    if buffer:
        yield buffer.rstrip(b"\r").decode("utf-8", errors="replace")


async def fetch_text(client: httpx.AsyncClient, url: str, **kwargs) -> str:
    async with open_allowed(client, url, **kwargs) as response:
        body = bytearray()
        async for chunk in _iter_capped(response):
            body += chunk
        return body.decode(response.encoding or "utf-8", errors="replace")
