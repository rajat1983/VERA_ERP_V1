import sys
from types import ModuleType

if "requests" not in sys.modules:
    dummy = ModuleType("requests")
    dummy.get = dummy.post = lambda *args, **kwargs: None
    sys.modules["requests"] = dummy
if "bs4" not in sys.modules:
    dummy_bs4 = ModuleType("bs4")
    dummy_bs4.BeautifulSoup = object
    sys.modules["bs4"] = dummy_bs4

from app import app


def test_root_redirects_to_shop_login(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    client = app.test_client()
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert "/login" in (resp.headers.get("Location") or "")
    assert "/platform/login" not in (resp.headers.get("Location") or "")


def test_shop_login_links_to_platform_login(monkeypatch):
    monkeypatch.setenv("VERA_AUTH", "1")
    client = app.test_client()
    resp = client.get("/login")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/platform/login" in html
    assert "Platform sign in" in html
    assert "Super Admin" in html
