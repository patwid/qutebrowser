# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Tests for qutebrowser.browser.webengine.cosmetic."""

import json

import pytest

pytest.importorskip("qutebrowser.qt.webenginecore")

from qutebrowser.qt.core import QUrl

from qutebrowser.browser.webengine import cosmetic
from qutebrowser.components import braveadblock


PROCEDURAL = {
    "selector": [
        {"type": "css-selector", "arg": ".post"},
        {"type": "has-text", "arg": "Sponsored"},
    ],
}


class FakeBlocker:

    """A stand-in for braveadblock.BraveAdBlocker."""

    def __init__(self):
        self.generic_calls = []

    def cosmetic_resources(self, url):
        if url.host() != "example.com":
            return None
        return braveadblock.CosmeticResources(
            hide_selectors=[".ad"],
            procedural=[PROCEDURAL],
            exceptions={".kept"},
            generic=True,
        )

    def scriptlets(self, url):
        if url.host() not in ["example.com", "xn--mnchen-3ya.example"]:
            return None
        return "setConstant(\"a\", \"{b}\");"

    def csp(self, url, *, frame=False):
        if url.host() != "example.com":
            return None
        kind = "frame" if frame else "page"
        return f"script-src 'self' /* {kind} {url.path()} */"

    def scriptlet_calls(self, url):
        if url.host() != "example.com":
            return []
        return [["setConstant", "a", "{b}"]]

    def generic_hide_selectors(self, *, classes, ids, exceptions):
        self.generic_calls.append((classes, ids, exceptions))
        return ["." + name for name in classes] + ["#" + name for name in ids]


@pytest.fixture
def blocker(monkeypatch):
    blocker = FakeBlocker()
    monkeypatch.setattr(braveadblock, "ad_blocker", blocker)
    return blocker


@pytest.fixture
def bridge(qapp):
    return cosmetic.CosmeticBridge()


def test_js_code(qapp):
    code = cosmetic.js_code()
    assert "QWebChannel" in code
    assert "window._qutebrowser.cosmetic" in code


def test_rules(bridge, blocker):
    rules = json.loads(bridge.rules("tok", "https://example.com/page"))
    assert rules == {
        "token": "tok",
        "enabled": True,
        "hide": [".ad"],
        "procedural": [PROCEDURAL],
        "generic": True,
    }


def test_scriptlets_code(blocker):
    code = cosmetic.scriptlets_code(QUrl("https://example.com/page"))
    assert code is not None
    # Only for the page it was meant for
    assert 'window.location.hostname !== "example.com"' in code
    assert 'setConstant("a", "{b}");' in code
    assert code.startswith("(function() {")
    assert code.rstrip().endswith("})();")


def test_scriptlets_code_idn(blocker):
    code = cosmetic.scriptlets_code(QUrl("https://münchen.example/"))
    assert code is not None
    assert '"xn--mnchen-3ya.example"' in code


def test_scriptlets_code_none(blocker, monkeypatch):
    assert cosmetic.scriptlets_code(QUrl("https://example.org/")) is None
    monkeypatch.setattr(braveadblock, "ad_blocker", None)
    assert cosmetic.scriptlets_code(QUrl("https://example.com/")) is None


def test_rules_disabled(bridge, blocker):
    assert json.loads(bridge.rules("tok", "https://example.org/")) == {
        "token": "tok", "enabled": False}


def test_rules_no_blocker(bridge, monkeypatch):
    monkeypatch.setattr(braveadblock, "ad_blocker", None)
    assert json.loads(bridge.rules("tok", "https://example.com/")) == {
        "token": "tok", "enabled": False}
    request = '{"token": "tok", "classes": ["a"], "ids": []}'
    assert json.loads(bridge.generic_selectors(request)) == {
        "token": "tok", "selectors": []}


def test_generic_selectors(bridge, blocker):
    bridge.rules("tok", "https://example.com/page")
    request = json.dumps(
        {"token": "tok", "classes": ["one", "two"], "ids": ["three"]})
    assert json.loads(bridge.generic_selectors(request)) == {
        "token": "tok", "selectors": [".one", ".two", "#three"]}
    assert blocker.generic_calls == [(["one", "two"], ["three"], {".kept"})]


def test_exceptions_reset(bridge, blocker):
    """Exceptions of a page must not apply to the next one."""
    bridge.rules("tok", "https://example.com/page")
    bridge.rules("tok", "https://example.org/page")
    bridge.generic_selectors('{"classes": ["one"], "ids": []}')
    assert blocker.generic_calls == [(["one"], [], set())]


@pytest.mark.parametrize("request_data, expected", [
    ("not json", ([], [])),
    ("[]", ([], [])),
    ('{"classes": "abc", "ids": 42}', ([], [])),
    ('{"classes": ["ok", 1, null, "", {"a": 1}]}', (["ok"], [])),
    (json.dumps({"ids": ["x" * 256, "x" * 257]}), ([], ["x" * 256])),
])
def test_generic_selectors_invalid(bridge, blocker, request_data, expected):
    """What a page sends us is validated."""
    answer = json.loads(bridge.generic_selectors(request_data))
    classes, ids = expected
    assert blocker.generic_calls == [(classes, ids, set())]
    assert answer["token"] is None


def test_generic_selectors_limit(bridge, blocker):
    names = [f"c{i}" for i in range(cosmetic._MAX_NAMES + 10)]
    bridge.generic_selectors(json.dumps({"classes": names, "ids": []}))
    assert len(blocker.generic_calls[0][0]) == cosmetic._MAX_NAMES


def _frame_url(what):
    return QUrl(f"qute-adblock:frame/{braveadblock.FRAME_TOKEN}/{what}")


def test_js_code_frame_url(qapp):
    """Our script in frames knows where to get its rules from."""
    code = cosmetic.js_code()
    assert "FRAME_URL" not in code
    assert f'"qute-adblock:frame/{braveadblock.FRAME_TOKEN}/"' in code


def test_frame_scriptlets_code():
    pytest.importorskip("qute_adblock")
    code = cosmetic.frame_scriptlets_code()
    url = f'"qute-adblock:frame/{braveadblock.FRAME_TOKEN}/scriptlets"'
    assert f'"GET", {url} + "?" + encodeURIComponent(' in code
    assert "function add_csp(" in code
    # The scriptlets with their helpers, and the ones which can be called
    assert "function setConstant(" in code
    assert "function safeSelf(" in code
    names = code.split("const scriptlets = {")[1].split("}")[0].split(", ")
    assert "setConstant" in names
    assert "trustedSetConstant" in names
    assert "safeSelf" not in names
    # Nothing but scriptlets
    assert "googletag" not in code


def test_frame_scriptlets_code_none(monkeypatch):
    cosmetic.frame_scriptlets_code.cache_clear()
    monkeypatch.setattr(cosmetic, "qute_adblock", None)
    try:
        assert cosmetic.frame_scriptlets_code() is None
    finally:
        cosmetic.frame_scriptlets_code.cache_clear()


def test_frame_response_scriptlets(blocker):
    data = cosmetic.frame_response(
        _frame_url("scriptlets"), QUrl("https://example.com"))
    assert json.loads(data) == {
        "calls": [["setConstant", "a", "{b}"]],
        "csp": "script-src 'self' /* frame  */",
    }

    data = cosmetic.frame_response(_frame_url("scriptlets"), QUrl("null"))
    assert json.loads(data) == {"calls": [], "csp": None}


@pytest.mark.parametrize("claimed, path", [
    # The frame tells us its URL, for rules about more than the host
    ("https%3A%2F%2Fexample.com%2Fsome%2Fpage%3Fx%3D1", "/some/page"),
    # ... which we only believe if QtWebEngine agrees about where it's from.
    ("https%3A%2F%2Fexample.org%2Fsome%2Fpage", ""),
    ("http%3A%2F%2Fexample.com%2Fsome%2Fpage", ""),
    ("https%3A%2F%2Fexample.com%3A8080%2Fsome%2Fpage", ""),
    # A frame without a URL of its own
    ("about%3Asrcdoc", ""),
    ("", ""),
])
def test_frame_response_location(blocker, claimed, path):
    data = cosmetic.frame_response(
        _frame_url(f"scriptlets?{claimed}"), QUrl("https://example.com"))
    assert json.loads(data)["csp"] == f"script-src 'self' /* frame {path} */"


def test_csp_code(blocker):
    code = cosmetic.csp_code(QUrl("https://example.com/page"))
    assert 'window.location.hostname !== "example.com"' in code
    assert 'add_csp("script-src \'self\' /* page /page */");' in code
    assert "function add_csp(" in code


def test_csp_code_none(blocker, monkeypatch):
    assert cosmetic.csp_code(QUrl("https://example.org/")) is None
    monkeypatch.setattr(braveadblock, "ad_blocker", None)
    assert cosmetic.csp_code(QUrl("https://example.com/")) is None


def test_frame_response_cosmetic(blocker):
    data = cosmetic.frame_response(
        _frame_url("cosmetic"), QUrl("https://example.com"))
    assert json.loads(data) == {
        "enabled": True,
        "hide": [".ad"],
        "procedural": [PROCEDURAL],
        "generic": True,
    }

    data = cosmetic.frame_response(
        _frame_url("cosmetic"), QUrl("https://example.org"))
    assert json.loads(data) == {"enabled": False}


def test_frame_response_generic(blocker):
    query = "%7B%22classes%22%3A%5B%22a%20b%22%5D%2C%22ids%22%3A%5B%22c%22%5D%7D"
    data = cosmetic.frame_response(
        _frame_url(f"generic?{query}"), QUrl("https://example.com"))
    assert json.loads(data) == {"selectors": [".a b", "#c"]}
    assert blocker.generic_calls == [(["a b"], ["c"], {".kept"})]


@pytest.mark.parametrize("origin, query", [
    ("https://example.org", "%7B%22classes%22%3A%5B%22a%22%5D%7D"),
    ("https://example.com", "nope"),
    ("https://example.com", "%5B%5D"),
    ("https://example.com", ""),
])
def test_frame_response_generic_nothing(blocker, origin, query):
    data = cosmetic.frame_response(
        _frame_url(f"generic?{query}"), QUrl(origin))
    assert json.loads(data) == {"selectors": []}
    assert not blocker.generic_calls


@pytest.mark.parametrize("url", [
    "qute-adblock:frame/wrong-token/scriptlets",
    "qute-adblock:frame/",
    "qute-adblock:some-redirect-key",
    f"qute-adblock:frame/{braveadblock.FRAME_TOKEN}/unknown",
    f"qute-adblock:frame/{braveadblock.FRAME_TOKEN}/",
    f"https://example.com/frame/{braveadblock.FRAME_TOKEN}/scriptlets",
])
def test_frame_response_denied(blocker, url):
    assert cosmetic.frame_response(
        QUrl(url), QUrl("https://example.com")) is None


def test_frame_response_no_blocker(monkeypatch):
    monkeypatch.setattr(braveadblock, "ad_blocker", None)
    assert cosmetic.frame_response(
        _frame_url("scriptlets"), QUrl("https://example.com")) is None
