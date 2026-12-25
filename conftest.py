"""Keeps the test suite off production and off the network.

storage.py (and most modules) call load_dotenv() at import, so on a machine with a real `.env` the suite used to
read the live Supabase project, and with a dummy SUPABASE_URL every unmocked read sat through storage._execute's
network retries (~16 s a test). Three guards, all before any project module is imported:

- load_dotenv() is a no-op, so no `.env` reaches the tests;
- every secret / Supabase variable is removed from the environment for each test (a test that needs one sets it
  with monkeypatch, as before);
- storage's real Supabase client can't be built (it raises at once, so nothing retries), and sockets refuse any
  non-loopback address. Tests that need Supabase keep faking `storage._client` (or the module's own `_client`)
  exactly as they did.
"""
import ipaddress
import os
import socket
import sys

import dotenv
import dotenv.main
import pytest


def _no_dotenv(*args, **kwargs):
    return False


dotenv.load_dotenv = _no_dotenv
dotenv.main.load_dotenv = _no_dotenv

SECRET_VARS = (
    "SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_KEY",
    "MISTRAL_API_KEY", "TYPESAFE_API_KEY", "LINKUP_API_KEY",
    "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET_NAME", "R2_PUBLIC_URL",
)
for _name in SECRET_VARS:
    os.environ.pop(_name, None)


class NetworkBlocked(RuntimeError):
    """A test tried to reach a non-loopback host or to build the real Supabase client."""


def _is_loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) and address else address
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _guarded_connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
        raise NetworkBlocked(f"network access blocked in tests: {address!r}")
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address):
        raise NetworkBlocked(f"network access blocked in tests: {address!r}")
    return _real_connect_ex(self, address)


socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex


def _blocked_create_client(*args, **kwargs):
    raise NetworkBlocked("the real Supabase client is blocked in tests: fake storage._client instead")


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    for name in SECRET_VARS:
        monkeypatch.delenv(name, raising=False)
    import storage
    monkeypatch.setattr(storage, "create_client", _blocked_create_client)
    monkeypatch.setattr(storage, "_supabase", None)
    monkeypatch.setattr(storage, "_news_matching_cache", {"rows": None, "at": 0.0})
    if "review" in sys.modules:     # the /review badge's in-process cache must not carry over between tests
        getattr(sys.modules["review"], "invalidate_pending_count", lambda: None)()
        getattr(sys.modules["review"], "_count_cache", {})["last_good"] = None
    if "web.edit_mode" in sys.modules:   # nor the owner's cached edit-mode flag
        sys.modules["web.edit_mode"]._cache.clear()
    if "investor_links" in sys.modules:   # nor the investor links/dismissals cache (migration 043)
        sys.modules["investor_links"].invalidate()
    yield
