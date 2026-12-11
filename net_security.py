"""SSRF guard for every outbound URL this app fetches on a user's behalf --
/api/ingest's submitted URL, main.py's scrape (both the httpx fast path and
the Playwright fallback), and the favicon/logo httpx fetches. Isolated in its
own module (no imports from taxonomy.py/competitor.py, and nothing there
imports this) so it can be unit tested standalone and reused by every caller
without those modules needing to know about it.

Threat model: a logged-in (non-owner) user submits an arbitrary URL to
/api/ingest, which this app fetches server-side with a real browser
(Playwright) and via httpx (favicons/logos). Confirmed exploitable
2026-09-21: http://127.0.0.1:9/ reached Page.goto() and was only stopped by
Chromium's own ERR_UNSAFE_PORT list -- this app itself filtered nothing.
Without a guard, that same request path can reach the app's own bound ports,
any service on localhost or the private/CGNAT network the app's host sits
on (loopback, RFC1918, Tailscale's 100.64.0.0/10 CGNAT range), or the cloud
metadata endpoint (169.254.169.254) -- classic SSRF.

Two-step check, deliberately not merged into one function:
  1. validate_outbound_url() -- scheme/credentials/hostname-shape checks,
     no I/O. Rejects disallowed schemes, embedded credentials (user:pass@),
     and IP literals (both normal dotted-quad/IPv6 and disguised decimal/
     octal/hex forms) that resolve to a banned range.
  2. check_host_resolution() -- resolves a hostname that passed step 1 (i.e.
     wasn't itself an IP literal) via DNS and checks every returned address.
     Rejects if ANY resolved address is banned, not just the first -- the
     caller can't control which address the underlying HTTP client/browser
     ultimately connects to, and a rebinding attacker only needs one bad
     answer to win.
assert_safe_url() runs both and is what most callers should use.

This is a point-in-time check: DNS can change between this check and the
moment the actual connection happens (rebinding), and a redirect to a new
host bypasses it entirely unless the caller re-checks each hop. Callers that
follow redirects (main.py's httpx helpers, news.py's feed reader, safe_get()
below for news_facts.py / site_finder.py) re-run assert_safe_url() on every
hop; Playwright's per-request context.route interception (main.py's
_scrape_playwright) re-runs it for every navigation/redirect/subresource the
browser itself issues, which is as close to connection-time as this app's
tooling allows.
"""

import ipaddress
import math
import re
import socket
import threading
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

import httpx


class UnsafeURLError(ValueError):
    """Raised when a URL fails the outbound-fetch SSRF guard. Subclasses
    ValueError so existing `except Exception` / `except ValueError` sites
    (e.g. enqueue_ingestion's malformed-URL handling, the favicon/logo
    fetchers' blanket `except Exception: pass`) keep working without being
    rewritten to know about this module.

    `redirects` records hops already consumed when an unsafe hop or redirect
    limit aborts a fetch; `bytes_consumed` records body bytes consumed before
    a stream failure. They are metadata on the existing exception type,
    not a new exception/API surface.
    """

    def __init__(self, *args, redirects: int = 0, bytes_consumed: int = 0):
        super().__init__(*args)
        self.redirects = redirects
        self.bytes_consumed = bytes_consumed


# RFC 6598 "Shared Address Space" (Carrier-Grade NAT) -- ipaddress.py does
# NOT classify this as is_private, but it's exactly the kind of address a
# self-hosted app can find itself reachable on behind a CGNAT/Tailscale
# network, so it's checked explicitly.
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

_ALLOWED_SCHEMES = ("http", "https")

# A single dot-separated label that WHATWG's URL "IPv4 number parsing"
# algorithm (implemented by every real browser, including the Chromium
# Playwright drives) treats as a numeric octet: 0x/0X-prefixed hex, a
# leading-zero octal run, or a plain decimal run. Python's ipaddress module
# is intentionally strict (rejects leading zeros, non-decimal digits, and
# non-4-part shorthand) and will raise ValueError on all of these -- which
# is correct for ipaddress, but means falling through to "must be a regular
# hostname, go resolve it via DNS" is wrong: a browser given the same string
# parses it as an IP literal and never does a DNS lookup at all. Any host
# whose labels are ALL numeric in one of these forms is therefore rejected
# outright here rather than treated as a hostname.
_NUMERIC_LABEL_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|0[0-7]+|[0-9]+)$")


def _is_ip_literal_disguised_as_hostname(host: str) -> bool:
    """True if every dot-separated label of `host` is a decimal/octal/hex
    number -- i.e. a real browser's URL parser (and, per RFC 6943 s3.1's
    documented ambiguity, some socket libraries) would read this as an IPv4
    address, even though ipaddress.ip_address(host) itself raises. Covers
    whole-host decimal (2130706433), whole-host hex (0x7f000001), whole-host
    octal (017700000001), and mixed dotted forms (0x7f.0.0.1).
    """
    labels = host.split(".")
    if not labels or any(not label for label in labels):
        return False
    return all(_NUMERIC_LABEL_RE.match(label) for label in labels)


def _is_banned_ip(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """The actual range check, applied to every resolved/literal address.
    Recurses into IPv4-mapped (::ffff:a.b.c.d) and the deprecated
    IPv4-compatible (::a.b.c.d) IPv6 forms -- ipaddress's own is_loopback/
    is_private on an IPv6Address do NOT unwrap either of these, so
    ::ffff:127.0.0.1 would otherwise sail through as "not loopback".
    """
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _is_banned_ip(mapped)
        if ip.packed[:12] == b"\x00" * 12 and int(ip) != 0 and int(ip) != 1:
            # Deprecated IPv4-compatible form (::a.b.c.d, RFC 4291 s2.5.5.1).
            # ::0 and ::1 are the unspecified/loopback IPv6 literals
            # themselves (already caught below by is_unspecified/
            # is_loopback) -- excluded here so they aren't double-unwrapped
            # into IPv4Address("0.0.0.1")-style nonsense.
            return _is_banned_ip(ipaddress.IPv4Address(ip.packed[12:]))

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    ):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return True
    return False


def validate_outbound_url(url: str) -> str:
    """Scheme/credentials/hostname-shape checks -- no I/O, safe to call from
    anywhere. Returns the lowercased hostname on success. Raises
    UnsafeURLError otherwise.

    Does NOT resolve a plain hostname (e.g. "example.com") -- a hostname
    that passes this still needs check_host_resolution() before it's safe to
    connect to, since it could resolve to a banned address. Use
    assert_safe_url() to run both in one call.
    """
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise UnsafeURLError(f"Schema not allowed: {parsed.scheme!r}")

    # Checked against the raw netloc too, not just .username/.password:
    # urlsplit only populates those from a *parseable* userinfo section, and
    # a malformed one (e.g. stray '@' the underlying HTTP client's parser
    # tolerates differently) could otherwise slip past a percent-encoded or
    # multi-'@' netloc without either attribute getting set.
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise UnsafeURLError("Credentials in URL (user:pass@host) are not allowed.")

    host = parsed.hostname
    if not host:
        raise UnsafeURLError("URL has no hostname.")
    host = host.lower()

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if _is_ip_literal_disguised_as_hostname(host):
            raise UnsafeURLError(f"Numeric IP literal disguised as hostname rejected: {host!r}")
        # A name typed instead of a URL ("Acme Capital") parses as a hostname; fail before a pointless DNS lookup.
        if any(c.isspace() for c in host) or "." not in host.strip("."):
            raise UnsafeURLError(f"{host!r} n'est pas une adresse de site (ex. exemple.com).")
        return host  # A real hostname -- caller must still resolve + check it.

    if _is_banned_ip(ip):
        raise UnsafeURLError(f"IP address not allowed: {ip}")
    return host


def _getaddrinfo(host: str, timeout: float | None):
    if timeout is None:
        return socket.getaddrinfo(host, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)

    addresses: list = []
    errors = []
    finished = threading.Event()

    def resolve():
        try:
            addresses.append(socket.getaddrinfo(host, None, family=socket.AF_UNSPEC,
                                                type=socket.SOCK_STREAM))
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    threading.Thread(target=resolve, daemon=True).start()
    if not finished.wait(timeout):
        raise UnsafeURLError(f"DNS resolution timed out for {host!r} after {timeout:g}s")
    if errors:
        raise errors[0]
    return addresses[0]


def check_host_resolution(host: str, *, timeout: float | None = None) -> list[str]:
    """Resolve `host` (all A/AAAA records) and reject if ANY resolved
    address is banned. Synchronous/blocking (plain socket.getaddrinfo) when
    `timeout` is None; a finite timeout runs the lookup in a daemon thread so
    a slow resolver cannot block the caller indefinitely.

    If `host` is itself an IP literal (validate_outbound_url already
    resolved that case, but callers may invoke this standalone), it's
    checked directly with no DNS lookup.
    """
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout < 0
    ):
        raise ValueError("DNS resolution timeout must be a finite non-negative number")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _is_banned_ip(ip):
            raise UnsafeURLError(f"IP address not allowed: {ip}")
        return [host]

    try:
        infos = _getaddrinfo(host, timeout)
    except socket.gaierror as e:
        raise UnsafeURLError(f"DNS resolution failed for {host!r}: {e}")
    except TimeoutError as e:
        if timeout is None:
            raise
        raise UnsafeURLError(f"DNS resolution timed out for {host!r}: {e}") from e

    resolved: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in infos:
        addr = sockaddr[0]
        ip = ipaddress.ip_address(addr)
        # Some resolvers synthesize IPv6 `::` when a host has only an A record;
        # ignore that placeholder, but keep the literal and all other banned
        # addresses blocked. An all-`::` result still fails below.
        if isinstance(ip, ipaddress.IPv6Address) and ip.is_unspecified:
            continue
        if _is_banned_ip(ip):
            raise UnsafeURLError(f"{host!r} resolves to a disallowed address ({ip}).")
        resolved.append(addr)

    if not resolved:
        raise UnsafeURLError(f"No addresses resolved for {host!r}.")
    return resolved


def assert_safe_url_with_timeout(url: str, *, dns_timeout: float) -> str:
    """Run the SSRF guard with an explicit bounded DNS resolution."""
    host = validate_outbound_url(url)
    check_host_resolution(host, timeout=dns_timeout)
    return host


def assert_safe_url(url: str) -> str:
    """validate_outbound_url() + check_host_resolution() -- the full,
    blocking check most callers should use before making one outbound
    request. Returns the hostname. Does NOT protect against a redirect to a
    different host discovered mid-request -- callers that follow redirects
    must call this again on each hop's URL (see main.py's _safe_httpx_get).
    """
    host = validate_outbound_url(url)
    check_host_resolution(host)
    return host


class CappedResponse(NamedTuple):
    status_code: int
    content: bytes
    encoding: str | None
    url: str
    redirects: int = 0


def _annotate_fetch_error(exc: Exception, *, redirects: int, bytes_consumed: int) -> None:
    """Attach cumulative-fetch metadata without replacing `exc`.

    httpx's response stream can raise errors outside its TransportError
    hierarchy (notably DecodingError) after yielding body bytes. Keep the
    original exception and traceback, and make metadata best-effort because a
    third-party exception may not allow arbitrary attributes.
    """
    for name, value in (("redirects", redirects), ("bytes_consumed", bytes_consumed)):
        try:
            setattr(exc, name, value)
        except Exception:
            pass


def safe_get(url: str, *, max_bytes: int, timeout: float, headers: dict | None = None,
             max_redirects: int = 5) -> CappedResponse:
    """GET `url` following redirects by hand, with assert_safe_url() on EVERY
    hop (a public URL that 302s to 127.0.0.1 or 169.254.169.254 is stopped at
    the hop), and the body read as a stream and cut at `max_bytes` instead of
    being buffered whole first. The per-hop loop is the one news.fetch_feed and
    main._safe_httpx_download use.

    Returns the final (non-redirect) response's status, its first `max_bytes`
    bytes, its declared encoding and its URL, whatever the status. Raises
    UnsafeURLError for an unsafe hop or more than `max_redirects` redirects,
    and the original fetch/stream errors. Fetch/stream errors expose
    `redirects` and `bytes_consumed` metadata on the original exception when
    the exception permits attributes.
    """
    current = url
    redirects = 0
    with httpx.Client(timeout=timeout, headers=headers or {}) as client:
        for _ in range(max_redirects + 1):
            body = bytearray()
            try:
                assert_safe_url(current)
            except UnsafeURLError as exc:
                # Preserve redirects already followed when the next hop is
                # unsafe; callers use this for cumulative budgets.
                exc.redirects = redirects
                raise
            try:
                with client.stream("GET", current, follow_redirects=False) as resp:
                    location = resp.headers.get("location") if resp.is_redirect else None
                    if location:
                        # `max_redirects` is a hard cap on redirect hops. The
                        # response that announces the next redirect is already
                        # requested; allow exactly N redirected requests, then
                        # block the request for hop N+1.
                        if redirects >= max_redirects:
                            raise UnsafeURLError(f"Too many redirects for {url!r}", redirects=redirects)
                        redirects += 1
                        current = urljoin(str(resp.url), location)
                        continue
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) >= max_bytes:
                            break
                    return CappedResponse(resp.status_code, bytes(body[:max_bytes]), resp.encoding, str(resp.url), redirects)
            except Exception as exc:
                # Preserve the original fetch/stream exception while exposing
                # redirects and body bytes already consumed to callers with
                # cumulative budgets. This includes httpx.DecodingError,
                # which is not a TransportError.
                _annotate_fetch_error(exc, redirects=redirects, bytes_consumed=len(body))
                raise
    raise UnsafeURLError(f"Too many redirects for {url!r}", redirects=redirects)
