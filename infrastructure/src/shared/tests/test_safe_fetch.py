"""Fetch safety rules (story 16.F5.1). No network: connections are injected."""

import gzip
import socket

import pytest

import safe_fetch
from safe_fetch import FetchError


class FakeExchange:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self._offset = 0
        self.closed = False

    def getheader(self, name):
        return self._headers.get(name.lower())

    def read(self, amount):
        chunk = self._body[self._offset : self._offset + amount]
        self._offset += len(chunk)
        return chunk

    def close(self):
        self.closed = True


def script(*exchanges):
    """An open_exchange that returns the given exchanges in order and records the URLs."""
    queue = list(exchanges)
    opened = []

    def open_exchange(parts, timeout):
        opened.append(parts.geturl())
        assert timeout == safe_fetch.SOCKET_TIMEOUT_SECONDS
        return queue.pop(0)

    open_exchange.opened = opened
    return open_exchange


@pytest.mark.parametrize(
    "address",
    ["10.0.0.1", "172.16.5.4", "192.168.1.1", "127.0.0.1", "169.254.169.254", "100.64.0.1",
     "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "fe80::1%eth0"],
)
def test_given_a_private_or_link_local_address_when_checked_then_it_is_not_public(address):
    assert safe_fetch.is_public_address(address) is False


@pytest.mark.parametrize("address", ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_given_a_public_address_when_checked_then_it_is_public(address):
    assert safe_fetch.is_public_address(address) is True


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://news.example.com/rss", "not_https"),
        ("ftp://news.example.com/rss", "not_https"),
        ("file:///etc/passwd", "not_https"),
        ("https://user:pw@news.example.com/rss", "bad_url"),
        ("https:///nohost", "bad_url"),
        ("https://news.example.com:8443/rss", "bad_port"),
        ("https://127.0.0.1/rss", "private_address"),
        ("https://[::1]/rss", "private_address"),
        ("https://169.254.169.254/latest/meta-data", "private_address"),
    ],
)
def test_given_a_forbidden_url_when_checked_then_fetch_error_with_a_reason(url, reason):
    with pytest.raises(FetchError) as caught:
        safe_fetch.check_url(url)

    assert caught.value.reason == reason


def test_given_a_normal_https_url_when_checked_then_it_is_accepted():
    assert safe_fetch.check_url("https://news.example.com/rss?x=1").hostname == "news.example.com"
    assert safe_fetch.check_url("https://news.example.com:443/rss").port == 443


def test_given_a_host_resolving_to_a_private_address_when_resolved_then_it_is_refused():
    def getaddrinfo(host, port, type):
        return [(socket.AF_INET, type, 6, "", ("10.1.2.3", port))]

    with pytest.raises(FetchError) as caught:
        safe_fetch.resolve_public_addresses("internal.example.com", 443, getaddrinfo)

    assert caught.value.reason == "private_address"


def test_given_a_host_with_one_private_answer_among_public_ones_when_resolved_then_it_is_refused():
    def getaddrinfo(host, port, type):
        return [
            (socket.AF_INET, type, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, type, 6, "", ("192.168.0.9", port)),
        ]

    with pytest.raises(FetchError):
        safe_fetch.resolve_public_addresses("mixed.example.com", 443, getaddrinfo)


def test_given_public_answers_when_resolved_then_they_are_returned():
    def getaddrinfo(host, port, type):
        return [(socket.AF_INET, type, 6, "", ("93.184.216.34", port))]

    assert safe_fetch.resolve_public_addresses("ok.example.com", 443, getaddrinfo) == ["93.184.216.34"]


def test_given_an_unknown_host_when_resolved_then_dns_failure():
    def getaddrinfo(host, port, type):
        raise socket.gaierror("no such host")

    with pytest.raises(FetchError) as caught:
        safe_fetch.resolve_public_addresses("nope.example.com", 443, getaddrinfo)

    assert caught.value.reason == "dns_failure"


def test_given_a_200_response_when_fetched_then_the_body_is_returned_and_the_connection_closed():
    exchange = FakeExchange(body=b"<rss/>")

    assert safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(exchange)) == b"<rss/>"
    assert exchange.closed


def test_given_a_redirect_when_fetched_then_the_new_location_is_followed_with_relative_urls_resolved():
    opener = script(
        FakeExchange(301, {"Location": "/moved/rss"}),
        FakeExchange(200, body=b"ok"),
    )

    assert safe_fetch.fetch("https://a.example.com/rss", open_exchange=opener) == b"ok"
    assert opener.opened == ["https://a.example.com/rss", "https://a.example.com/moved/rss"]


@pytest.mark.parametrize(
    ("location", "reason"),
    [
        ("http://a.example.com/plain", "not_https"),
        ("https://127.0.0.1/admin", "private_address"),
        ("https://169.254.169.254/latest/meta-data/", "private_address"),
        ("https://a.example.com:9000/odd", "bad_port"),
    ],
)
def test_given_a_redirect_to_a_forbidden_target_when_fetched_then_it_is_refused_before_connecting(location, reason):
    opener = script(FakeExchange(302, {"Location": location}))

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=opener)

    assert caught.value.reason == reason
    assert opener.opened == ["https://a.example.com/rss"]


def test_given_an_endless_redirect_chain_when_fetched_then_too_many_redirects():
    opener = script(*[FakeExchange(302, {"Location": "https://a.example.com/again"}) for _ in range(10)])

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=opener)

    assert caught.value.reason == "too_many_redirects"
    assert len(opener.opened) == safe_fetch.MAX_REDIRECTS + 1


def test_given_a_redirect_without_location_when_fetched_then_bad_redirect():
    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(FakeExchange(302)))

    assert caught.value.reason == "bad_redirect"


@pytest.mark.parametrize("status", [403, 404, 500])
def test_given_an_error_status_when_fetched_then_the_status_is_the_reason(status):
    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(FakeExchange(status)))

    assert caught.value.reason == f"http_{status}"


def test_given_a_body_over_2_mb_when_fetched_then_too_large():
    big = FakeExchange(body=b"x" * (safe_fetch.MAX_BYTES + 1))

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(big))

    assert caught.value.reason == "too_large"


def test_given_a_body_of_exactly_2_mb_when_fetched_then_it_is_accepted():
    body = b"x" * safe_fetch.MAX_BYTES

    assert safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(FakeExchange(body=body))) == body


def test_given_gzip_when_fetched_then_the_body_is_decompressed():
    exchange = FakeExchange(headers={"Content-Encoding": "gzip"}, body=gzip.compress(b"<rss>hello</rss>"))

    assert safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(exchange)) == b"<rss>hello</rss>"


def test_given_a_gzip_bomb_when_fetched_then_too_large_after_decompression():
    bomb = gzip.compress(b"\0" * (safe_fetch.MAX_BYTES * 20))
    assert len(bomb) < safe_fetch.MAX_BYTES

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch(
            "https://a.example.com/rss",
            open_exchange=script(FakeExchange(headers={"Content-Encoding": "gzip"}, body=bomb)),
        )

    assert caught.value.reason == "too_large"


def test_given_an_unknown_content_encoding_when_fetched_then_it_is_refused():
    exchange = FakeExchange(headers={"Content-Encoding": "br"}, body=b"x")

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=script(exchange))

    assert caught.value.reason == "unsupported_encoding"


def test_given_a_slow_response_when_the_total_time_runs_out_then_timeout():
    ticks = iter([0.0, 100.0, 200.0, 300.0])

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch(
            "https://a.example.com/rss",
            open_exchange=script(FakeExchange(body=b"x" * 10)),
            clock=lambda: next(ticks),
        )

    assert caught.value.reason == "timeout"


def test_given_a_socket_timeout_when_connecting_then_timeout():
    def open_exchange(parts, timeout):
        raise TimeoutError()

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=open_exchange)

    assert caught.value.reason == "timeout"


def test_given_a_connection_error_when_connecting_then_network_error():
    def open_exchange(parts, timeout):
        raise ConnectionResetError()

    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch("https://a.example.com/rss", open_exchange=open_exchange)

    assert caught.value.reason == "network_error"


def test_the_user_agent_says_what_the_client_is():
    assert safe_fetch.USER_AGENT.startswith("KnotifyNewsIngest/")
    assert "Mozilla" not in safe_fetch.USER_AGENT


def test_given_extra_headers_when_building_a_fetch_then_they_reach_the_request(monkeypatch):
    sent = {}

    class FakeConnection:
        def __init__(self, host, timeout, resolve):
            pass

        def request(self, method, target, headers):
            sent.update(method=method, target=target, headers=headers)

        def getresponse(self):
            class Response:
                status = 200

                def getheader(self, name):
                    return None

                def read(self, amount):
                    return b""

            return Response()

        def close(self):
            pass

    monkeypatch.setattr(safe_fetch, "_PinnedHTTPSConnection", FakeConnection)
    fetcher = safe_fetch.build_fetch(
        user_agent="KnotifyReelsIngest/1.0 (test)", extra_headers={"X-Goog-Api-Key": "k"}
    )

    fetcher("https://api.example.com/v3/videos?id=a")

    assert sent["headers"]["User-Agent"] == "KnotifyReelsIngest/1.0 (test)"
    assert sent["headers"]["X-Goog-Api-Key"] == "k"
    assert sent["headers"]["Accept"] == "application/json"
    assert sent["target"] == "/v3/videos?id=a"


def test_given_a_redirect_when_probing_then_status_and_location_are_returned_unfollowed():
    opener = script(FakeExchange(status=303, headers={"Location": "/watch?v=abc"}))

    result = safe_fetch.probe_redirect(
        "https://www.example.com/shorts/abc", user_agent="x", open_exchange=opener
    )

    assert result == (303, "/watch?v=abc")
    assert opener.opened == ["https://www.example.com/shorts/abc"]


def test_given_a_private_address_when_probing_then_it_is_refused():
    with pytest.raises(FetchError) as caught:
        safe_fetch.probe_redirect("https://127.0.0.1/shorts/abc", user_agent="x")

    assert caught.value.reason == "private_address"


def test_given_a_400_with_a_body_when_fetched_as_a_response_then_status_and_body_are_returned():
    exchange = FakeExchange(400, body=b'{"error":{"code":24}}')

    status, body = safe_fetch.fetch_response("https://a.example.com/x", open_exchange=script(exchange))

    assert (status, body) == (400, b'{"error":{"code":24}}')
    assert exchange.closed


def test_given_a_redirect_when_fetched_as_a_response_then_it_is_followed_and_the_final_status_returned():
    opener = script(FakeExchange(301, {"Location": "https://b.example.com/y"}), FakeExchange(200, body=b"ok"))

    assert safe_fetch.fetch_response("https://a.example.com/x", open_exchange=opener) == (200, b"ok")


def test_given_a_forbidden_url_when_fetched_as_a_response_then_it_is_still_refused():
    with pytest.raises(FetchError) as caught:
        safe_fetch.fetch_response("http://a.example.com/x", open_exchange=script())

    assert caught.value.reason == "not_https"

