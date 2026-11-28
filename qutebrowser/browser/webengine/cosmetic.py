# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Applying the cosmetic rules of the adblock lists to pages.

For hiding elements, the work is split between javascript/cosmetic.js running
in the page, and the adblock engine in components/braveadblock.py.
CosmeticBridge connects the two via a QWebChannel, which is only exposed to
our own (isolated) JavaScript world, not to the page.

Scriptlets are different: They need to run in the world of the page, before
its own scripts. Asking for them over the channel would be too late, so
scriptlets_code() is used when a navigation starts instead.

Neither works for frames inside a page: The channel is only available to the
main frame, and scripts added when a frame starts to navigate don't apply to
it anymore. Thus, the scripts in a frame ask for what applies to it with a
request to a URL only they know (see frame_response()), which is answered
based on the origin QtWebEngine tells us the request is coming from. For the
scriptlets this is done synchronously, by frame_scriptlets_code().
"""

import re
import json
import base64
import functools
import urllib.parse
from typing import Any

from qutebrowser.qt.core import pyqtSlot, QObject, QUrl, QFile, QIODevice
from qutebrowser.qt.webchannel import QWebChannel
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript

from qutebrowser.components import braveadblock
from qutebrowser.utils import log, resources, javascript

try:
    import qute_adblock
except ImportError:
    qute_adblock = None  # type: ignore[assignment]

# Limits for what we accept from a page, as class names and IDs are entirely
# up to it.
_MAX_NAMES = 10000
_MAX_NAME_LENGTH = 256

# The scriptlets are picked when a navigation starts, which might then end up
# somewhere else, or nowhere at all, hence the check.
#
# scriptletGlobals is what uBlock Origin uses to pass settings to them, we
# don't have any.
_SCRIPTLETS_TEMPLATE = """
(function() {{
if (window.location.hostname !== {host}) {{
    return;
}}
const scriptletGlobals = {{}};
{code}
}})();
""".lstrip()


# Unlike the main frame, a frame doesn't know its scriptlets yet, so it comes
# with all of them and asks which ones to run. It can't ask for their code
# instead, as it would need eval() to run it, which pages can disallow.
#
# The functions are only compiled once they are called. The page can't have
# tampered with anything yet, as this runs before its scripts.
_FRAME_SCRIPTLETS_TEMPLATE = """
(function() {{
if (window.top === window) {{
    return;
}}
let calls = null;
try {{
    const request = new XMLHttpRequest();
    request.open("GET", {url}, false);
    request.send();
    calls = JSON.parse(request.responseText);
}} catch (err) {{
    // Disabled for the page, or the frame isn't allowed to do such requests.
    return;
}}
if (!Array.isArray(calls) || !calls.length) {{
    return;
}}
const scriptletGlobals = {{}};
{code}
const scriptlets = {{{names}}};
for (const [name, ...args] of calls) {{
    if (Object.hasOwn(scriptlets, name)) {{
        try {{
            scriptlets[name](...args);
        }} catch (err) {{
            // Like when they are called in the main frame.
        }}
    }}
}}
}})();
""".lstrip()

_FUNCTION_NAME_RE = re.compile(r"function\s+([A-Za-z_$][\w$]*)\s*\(")


def _frame_url(what: str) -> str:
    """Get the URL a frame requests to get something from frame_response()."""
    return (f"{braveadblock.REDIRECT_SCHEME}:{braveadblock.FRAME_PATH}/"
            f"{braveadblock.FRAME_TOKEN}/{what}")


@functools.cache
def js_code() -> str:
    """Get the JavaScript to inject into pages."""
    qwebchannel_js = QFile(':/qtwebchannel/qwebchannel.js')
    if not qwebchannel_js.open(QIODevice.OpenModeFlag.ReadOnly):
        raise OSError(f"Failed to read qwebchannel.js: {qwebchannel_js.errorString()}")
    try:
        qwebchannel_code = bytes(qwebchannel_js.readAll()).decode('utf-8')
    finally:
        qwebchannel_js.close()

    return javascript.wrap_global(
        'cosmetic',
        qwebchannel_code,
        resources.read_file('javascript/cosmetic.js').replace(
            '"{{FRAME_URL}}"', json.dumps(_frame_url(""))),
    )


@functools.cache
def frame_scriptlets_code() -> str | None:
    """Get the JavaScript running scriptlets in frames, for the world of pages.

    Return:
        None if we don't have any scriptlets.
    """
    scriptlets = None if qute_adblock is None else qute_adblock.scriptlets()
    if scriptlets is None:
        return None

    sources = []
    names = []
    for resource in json.loads(scriptlets):
        if "dependencies" not in resource:
            # Not a scriptlet, but something requests are redirected to.
            continue
        source = base64.b64decode(resource["content"]).decode("utf-8")
        sources.append(source)
        if resource["kind"]["mime"] == "application/javascript":
            # Something rules can use, rather than a helper function.
            match = _FUNCTION_NAME_RE.match(source)
            if match is not None:
                names.append(match.group(1))

    return _FRAME_SCRIPTLETS_TEMPLATE.format(
        url=json.dumps(_frame_url("scriptlets")),
        code="\n".join(sources),
        names=", ".join(sorted(set(names))),
    )


def _frame_rules(blocker: braveadblock.BraveAdBlocker, url: QUrl) -> dict[str, Any]:
    """Get what cosmetic.js in a frame gets instead of CosmeticBridge.rules()."""
    found = blocker.cosmetic_resources(url)
    if found is None:
        return {'enabled': False}
    return {
        'enabled': True,
        'hide': found.hide_selectors,
        'procedural': found.procedural,
        'generic': found.generic,
    }


def _frame_generic_selectors(
    blocker: braveadblock.BraveAdBlocker, url: QUrl, query: str
) -> dict[str, Any]:
    """The same for CosmeticBridge.generic_selectors()."""
    found = blocker.cosmetic_resources(url)
    try:
        data = json.loads(urllib.parse.unquote(query))
    except ValueError:
        data = None
    if found is None or not isinstance(data, dict):
        return {'selectors': []}
    return {
        'selectors': blocker.generic_hide_selectors(
            classes=_names(data.get('classes')),
            ids=_names(data.get('ids')),
            exceptions=found.exceptions,
        ),
    }


def frame_response(url: QUrl, initiator: QUrl) -> bytes | None:
    """Answer the request of a frame for the rules applying to it, as JSON.

    Args:
        url: The URL which was requested.
        initiator: The origin of the frame, according to QtWebEngine. A frame
                   without a URL of its own (e.g. about:blank) has the one of
                   the frame it was created by.

    Return:
        None for a request which didn't come from our JavaScript.
    """
    blocker = braveadblock.ad_blocker
    prefix = _frame_url("")
    requested = url.toString(QUrl.ComponentFormattingOption.FullyEncoded)
    if blocker is None or not requested.startswith(prefix):
        return None
    what, _sep, query = requested.removeprefix(prefix).partition("?")

    # Rules are per host, so the origin is all we need. If it's not one of a
    # web page (e.g. "null" for a sandboxed frame), there are no rules.
    answer: Any
    if what == "scriptlets":
        answer = blocker.scriptlet_calls(initiator)
    elif what == "cosmetic":
        answer = _frame_rules(blocker, initiator)
    elif what == "generic":
        answer = _frame_generic_selectors(blocker, initiator, query)
    else:
        return None
    return json.dumps(answer).encode("utf-8")


def scriptlets_code(url: QUrl) -> str | None:
    """Get the JavaScript to run in the world of the page with the given URL.

    Return:
        None if there is nothing to run.
    """
    blocker = braveadblock.ad_blocker
    code = None if blocker is None else blocker.scriptlets(url)
    if code is None:
        return None

    log.network.debug(f"Scriptlets for {url.toDisplayString()}")
    # What location.hostname is going to be
    host = bytes(QUrl.toAce(url.host())).decode('ascii')
    return _SCRIPTLETS_TEMPLATE.format(host=json.dumps(host), code=code)


def _names(value: object) -> list[str]:
    """Validate a list of class names or IDs coming from a page."""
    if not isinstance(value, list):
        return []
    return [name for name in value[:_MAX_NAMES]
            if isinstance(name, str) and 0 < len(name) <= _MAX_NAME_LENGTH]


class CosmeticBridge(QObject):

    """The object javascript/cosmetic.js talks to, one per page.

    Attributes:
        _exceptions: Selectors which must not be hidden on the current page.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._exceptions: set[str] = set()
        self._channel = QWebChannel(self)
        self._channel.registerObject('cosmetic', self)

    def install(self, page: QWebEnginePage) -> None:
        """Make this object available to our JavaScript in the given page."""
        page.setWebChannel(
            self._channel, QWebEngineScript.ScriptWorldId.ApplicationWorld)

    @pyqtSlot(str, str, result=str)
    def rules(self, token: str, urlstr: str) -> str:
        """Get the rules applying to a page, as JSON.

        Args:
            token: A token identifying the document asking, which is part of
                   the answer.
            urlstr: The URL of the page.
        """
        self._exceptions = set()
        blocker = braveadblock.ad_blocker
        url = QUrl(urlstr)
        found = None if blocker is None else blocker.cosmetic_resources(url)
        if found is None:
            log.network.debug(
                f"Cosmetic rules disabled for {url.toDisplayString()}")
            return json.dumps({'token': token, 'enabled': False})

        log.network.debug(
            f"Cosmetic rules for {url.toDisplayString()}: "
            f"{len(found.hide_selectors)} hidden, "
            f"{len(found.procedural)} procedural, "
            f"{len(found.exceptions)} exceptions, generic: {found.generic}")
        self._exceptions = found.exceptions
        return json.dumps({
            'token': token,
            'enabled': True,
            'hide': found.hide_selectors,
            'procedural': found.procedural,
            'generic': found.generic,
        })

    @pyqtSlot(str, result=str)
    def generic_selectors(self, request: str) -> str:
        """Get the selectors to hide for some classes and IDs, as JSON.

        Args:
            request: A JSON object with a "classes" and an "ids" list, and
                     the token of the document asking.
        """
        try:
            data = json.loads(request)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}

        blocker = braveadblock.ad_blocker
        selectors = [] if blocker is None else blocker.generic_hide_selectors(
            classes=_names(data.get('classes')),
            ids=_names(data.get('ids')),
            exceptions=self._exceptions,
        )
        return json.dumps({'token': data.get('token'), 'selectors': selectors})
