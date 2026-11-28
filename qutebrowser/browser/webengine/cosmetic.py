# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Applying the cosmetic rules of the adblock lists to pages.

For hiding elements, the work is split between javascript/cosmetic.js running
in the page, and the adblock engine in components/braveadblock.py.
CosmeticBridge connects the two via a QWebChannel, which is only exposed to
our own (isolated) JavaScript world, not to the page.

Scriptlets are different: They need to run in the world of the page, before
its own scripts. Asking for them from inside the page would be too late, so
scriptlets_code() is used when a navigation starts instead.
"""

import json
import functools

from qutebrowser.qt.core import pyqtSlot, QObject, QUrl, QFile, QIODevice
from qutebrowser.qt.webchannel import QWebChannel
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript

from qutebrowser.components import braveadblock
from qutebrowser.utils import log, resources, javascript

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
        resources.read_file('javascript/cosmetic.js'),
    )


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
