"""Safe HTTPS fetching shared by the news ingest (16.F5.1) and the reels ingest (16.F6.1).

Lives in `src/shared/` and is copied into a function's zip by build_package.py
when the function lists it in `shared_modules.txt`.

Feed addresses are reviewed, but article pages and redirects are not, so every
request goes through the same rules:

  - https only, default port only, no credentials in the address;
  - the host must resolve to public addresses only. The check runs when the
    connection is made and the connection is then opened to the address that
    was checked, so a DNS answer that changes between check and connect
    cannot slip through. Redirects are followed by hand and every hop is
    checked the same way;
  - 5 s socket timeout, 15 s for the whole request, 2 MB limit (also after
    decompression);
  - an honest User-Agent. We never pretend to be a browser. `USER_AGENT` is the
    news ingest's; other callers pass their own to `build_fetch`.

`fetch` takes the connection opener as an argument so the redirect and size
rules are tested without a network.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
import zlib
import functools
from typing import Callable, Mapping, Protocol
from urllib.parse import SplitResult, urljoin, urlsplit

USER_AGENT = "KnotifyNewsIngest/1.0 (feed reader for the Knotify app)"
DEFAULT_ACCEPT = (
    "application/rss+xml, application/atom+xml, application/xml, text/xml, "
    "text/html;q=0.5, */*;q=0.1"
)
SOCKET_TIMEOUT_SECONDS = 5.0
TOTAL_TIMEOUT_SECONDS = 15.0
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK_BYTES = 64 * 1024


class FetchError(Exception):
    """A fetch that must be abandoned. `reason` is a short stable code for logs."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Exchange(Protocol):
    status: int

    def getheader(self, name: str) -> str | None: ...

    def read(self, amount: int) -> bytes: ...

    def close(self) -> None: ...


OpenExchange = Callable[[SplitResult, float], Exchange]


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url: str) -> SplitResult:
    """Return the parsed URL, or raise FetchError when it breaks the rules."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise FetchError("not_https")
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise FetchError("bad_url")
    try:
        port = parts.port
    except ValueError as exc:
        raise FetchError("bad_url") from exc
    if port not in (None, 443):
        raise FetchError("bad_port")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        return parts
    if not is_public_address(parts.hostname):
        raise FetchError("private_address")
    return parts


def resolve_public_addresses(
    host: str, port: int, getaddrinfo: Callable = socket.getaddrinfo
) -> list[str]:
    """Resolve `host`; refuse it when any answer is not a public address."""
    try:
        answers = getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("dns_failure") from exc
    addresses = [answer[4][0] for answer in answers]
    if not addresses:
        raise FetchError("dns_failure")
    if not all(is_public_address(address) for address in addresses):
        raise FetchError("private_address")
    return addresses


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to an address that has just passed `resolve_public_addresses`."""

    def __init__(self, host: str, timeout: float, resolve: Callable[[str, int], list[str]]):
        super().__init__(host, 443, timeout=timeout)
        self._resolve = resolve
        self._tls_context = ssl.create_default_context()

    def connect(self) -> None:
        last_error: OSError | None = None
        for address in self._resolve(self.host, 443):
            try:
                raw = socket.create_connection((address, 443), self.timeout)
            except OSError as exc:
                last_error = exc
                continue
            self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)
            return
        raise last_error or FetchError("dns_failure")


class _PinnedExchange:
    def __init__(self, connection: http.client.HTTPSConnection, response: http.client.HTTPResponse):
        self._connection = connection
        self._response = response
        self.status = response.status

    def getheader(self, name: str) -> str | None:
        return self._response.getheader(name)

    def read(self, amount: int) -> bytes:
        return self._response.read(amount)

    def close(self) -> None:
        self._connection.close()


def open_pinned_exchange(
    parts: SplitResult,
    timeout: float,
    *,
    user_agent: str = USER_AGENT,
    accept: str = DEFAULT_ACCEPT,
    extra_headers: Mapping[str, str] | None = None,
) -> Exchange:
    connection = _PinnedHTTPSConnection(parts.hostname, timeout, resolve_public_addresses)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        connection.request(
            "GET",
            target,
            headers={
                "User-Agent": user_agent,
                "Accept": accept,
                "Accept-Encoding": "gzip",
                **(extra_headers or {}),
            },
        )
        return _PinnedExchange(connection, connection.getresponse())
    except BaseException:
        connection.close()
        raise


def _read_capped(exchange: Exchange, deadline: float, clock: Callable[[], float]) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        if clock() > deadline:
            raise FetchError("timeout")
        chunk = exchange.read(_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise FetchError("too_large")
        chunks.append(chunk)
    body = b"".join(chunks)
    encoding = (exchange.getheader("Content-Encoding") or "identity").lower()
    if encoding == "identity":
        return body
    if encoding != "gzip":
        raise FetchError("unsupported_encoding")
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        decoded = decompressor.decompress(body, MAX_BYTES + 1)
    except zlib.error as exc:
        raise FetchError("bad_encoding") from exc
    if len(decoded) > MAX_BYTES:
        raise FetchError("too_large")
    return decoded


def _fetch(
    url: str,
    open_exchange: OpenExchange,
    clock: Callable[[], float],
    *,
    read_any_status: bool,
) -> tuple[int, bytes]:
    deadline = clock() + TOTAL_TIMEOUT_SECONDS
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        parts = check_url(current)
        try:
            exchange = open_exchange(parts, SOCKET_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise FetchError("timeout") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise FetchError("network_error") from exc
        try:
            if exchange.status in _REDIRECT_STATUSES:
                location = exchange.getheader("Location")
                if not location:
                    raise FetchError("bad_redirect")
                current = urljoin(current, location)
                continue
            if exchange.status != 200 and not read_any_status:
                raise FetchError(f"http_{exchange.status}")
            return exchange.status, _read_capped(exchange, deadline, clock)
        except TimeoutError as exc:
            raise FetchError("timeout") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise FetchError("network_error") from exc
        finally:
            exchange.close()
    raise FetchError("too_many_redirects")


def fetch(
    url: str,
    *,
    open_exchange: OpenExchange = open_pinned_exchange,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """GET `url` and return the body, following at most MAX_REDIRECTS redirects."""
    return _fetch(url, open_exchange, clock, read_any_status=False)[1]


def fetch_response(
    url: str,
    *,
    open_exchange: OpenExchange = open_pinned_exchange,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[int, bytes]:
    """Like `fetch`, but any final status is returned with its body instead of raised.

    For APIs that explain a refusal in the body of a 4xx answer.
    """
    return _fetch(url, open_exchange, clock, read_any_status=True)


def build_fetch(
    *,
    user_agent: str,
    accept: str = "application/json",
    extra_headers: Mapping[str, str] | None = None,
) -> Callable[[str], bytes]:
    """A `fetch(url)` that identifies itself as `user_agent`.

    `extra_headers` carries credentials (for example an API key header), so a
    secret never appears in a URL and never reaches a log line.
    """
    opener = functools.partial(
        open_pinned_exchange, user_agent=user_agent, accept=accept, extra_headers=extra_headers
    )
    return lambda url: fetch(url, open_exchange=opener)


def probe_redirect(
    url: str,
    *,
    user_agent: str,
    open_exchange: OpenExchange | None = None,
) -> tuple[int, str | None]:
    """One request without following redirects: (status, Location header).

    The address rules still apply. The body is never read.
    """
    parts = check_url(url)
    opener = open_exchange or functools.partial(
        open_pinned_exchange, user_agent=user_agent, accept="text/html"
    )
    try:
        exchange = opener(parts, SOCKET_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise FetchError("timeout") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError("network_error") from exc
    try:
        return exchange.status, exchange.getheader("Location")
    finally:
        exchange.close()


def build_fetch_response(
    *, user_agent: str, accept: str = "application/json"
) -> Callable[[str], tuple[int, bytes]]:
    """A `fetch_response(url)` that identifies itself as `user_agent`."""
    opener = functools.partial(open_pinned_exchange, user_agent=user_agent, accept=accept)
    return lambda url: fetch_response(url, open_exchange=opener)
