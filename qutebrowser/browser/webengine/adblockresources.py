# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Getting the scriptlets and redirect resources of uBlock Origin.

Rules of adblock lists can run scriptlets on pages, and have requests replaced
by redirect resources. Both are part of uBlock Origin rather than of the
lists, which start to use new ones soon after uBlock Origin got them. Thus, we
get them from its sources whenever we get the lists.

Those sources are JavaScript modules, so we need something running JavaScript
to get at what's in there, which is what we have QtWebEngine for:
javascript/adblock_export.js runs in a page nobody gets to see, importing the
modules it needs. It finds them next to itself at a URL with our own scheme,
where we answer requests with what we fetched from where the sources are. The
page isn't a web page, so that doesn't work the other way round.
"""

import secrets
import functools

from qutebrowser.qt import sip
from qutebrowser.qt.core import (pyqtSignal, pyqtSlot, QObject, QUrl, QBuffer,
                                 QIODevice)
from qutebrowser.qt.webenginecore import (QWebEnginePage, QWebEngineProfile,
                                          QWebEngineSettings,
                                          QWebEngineUrlRequestJob)

from qutebrowser.api import downloads
from qutebrowser.components import braveadblock
from qutebrowser.utils import log, resources, utils, usertypes

# The first part of the path of URLs with our scheme the page is at. What
# follows is the token of the export, and a path relative to the sources.
EXPORT_PATH = "/export/"

# How long an export may take (ms).
_TIMEOUT = 2 * 60 * 1000

_PAGE_TEMPLATE = """
<!DOCTYPE html>
<html>
    <head>
        <meta charset="utf-8">
        <title>running</title>
    </head>
    <body>
        <script type="module">
{code}
        </script>
    </body>
</html>
""".lstrip()

# What the page can get from the sources.
_SOURCE_PREFIXES = ("src/js/", "src/web_accessible_resources/")

# All exports which are running, by their token.
_running: dict[str, "ResourceExport"] = {}


class _ExportPage(QWebEnginePage):

    """The page doing the work, telling us what goes wrong in there."""

    def javaScriptConsoleMessage(self, _level, message, line, source):
        """Log messages of the page."""
        log.network.debug(
            f"Adblock resource export: {message} ({utils.elide(source, 80)}:{line})")


class ResourceExport(QObject):

    """A single export of the resources of uBlock Origin.

    Attributes:
        _base_url: Where the sources are.
        _token: What's in the URL of our page, so that only the page itself
                gets us to fetch things.
        _page: The page doing the work.
        _timer: Makes sure we come to an end.
        _fetches: What we are currently getting for the page.

    Signals:
        finished: Emitted once with the resources for the engine (as JSON),
                  or None if we could not get them.
    """

    finished = pyqtSignal(object)

    def __init__(self, base_url: QUrl, profile: QWebEngineProfile,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        # So that relative paths are inside of it
        base = base_url.toString()
        self._base_url = QUrl(base if base.endswith("/") else base + "/")
        self._token = secrets.token_urlsafe(16)
        self._fetches: set[downloads.TempDownload] = set()

        self._timer = usertypes.Timer(self, name='adblock-resource-export')
        self._timer.setSingleShot(True)
        self._timer.setInterval(_TIMEOUT)
        self._timer.timeout.connect(
            functools.partial(self._finish, None, "Timed out"))

        self._page: QWebEnginePage | None = _ExportPage(profile, self)
        # No matter what's set for web pages
        self._page.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        self._page.titleChanged.connect(self._on_title_changed)

    def start(self) -> None:
        """Start to export, which ends with the finished signal."""
        assert self._page is not None
        _running[self._token] = self
        self._timer.start()
        scheme = braveadblock.REDIRECT_SCHEME
        self._page.load(
            QUrl(f"{scheme}:{EXPORT_PATH}{self._token}/index.html"))

    def _reply(self, job: QWebEngineUrlRequestJob, mimetype: str,
               data: bytes) -> None:
        buf = QBuffer(parent=job)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        buf.write(data)
        buf.seek(0)
        buf.close()
        job.reply(mimetype.encode('ascii'), buf)

    def handle_request(self, job: QWebEngineUrlRequestJob, path: str) -> None:
        """Answer a request of our page.

        Args:
            job: The request.
            path: What it wants, relative to our page.
        """
        if path == "index.html":
            page = _PAGE_TEMPLATE.format(
                code=resources.read_file('javascript/adblock_export.js'))
            self._reply(job, 'text/html', page.encode('utf-8'))
            return

        if not path.startswith(_SOURCE_PREFIXES) or ".." in path:
            log.network.debug(f"Adblock resource export: Denying {path}")
            job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
            return

        # Failing is something for whoever started us to tell the user.
        fetch = downloads.download_temp(
            self._base_url.resolved(QUrl(path)), quiet=True)
        self._fetches.add(fetch)
        fetch.finished.connect(
            functools.partial(self._on_fetch_finished, fetch, job, path))

    def _on_fetch_finished(self, fetch: downloads.TempDownload,
                           job: QWebEngineUrlRequestJob, path: str) -> None:
        self._fetches.discard(fetch)
        try:
            if sip.isdeleted(job):
                # The page is gone already.
                return
            if not fetch.successful:
                log.network.debug(
                    f"Adblock resource export: Getting {path} failed")
                job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
                return

            fetch.fileobj.seek(0)
            # What they are served as doesn't tell us much (e.g. text/plain).
            is_module = path.endswith(".js")
            self._reply(
                job,
                'text/javascript' if is_module else 'application/octet-stream',
                fetch.fileobj.read())
        finally:
            fetch.fileobj.close()

    @pyqtSlot(str)
    def _on_title_changed(self, title: str) -> None:
        if self._page is None:
            return
        if title == "done":
            self._page.runJavaScript(
                "window.qute_export",
                functools.partial(self._finish, error=None))
        elif title == "failed":
            self._page.runJavaScript(
                "window.qute_export_error",
                lambda error: self._finish(None, error=str(error)))

    def _finish(self, exported: object, error: str | None) -> None:
        """Hand out what we got and clean up, unless that happened already."""
        if self._page is None:
            return
        self._timer.stop()
        _running.pop(self._token, None)
        self._page.deleteLater()
        self._page = None

        if error is not None:
            log.network.debug(f"Adblock resource export failed: {error}")
        self.finished.emit(exported if isinstance(exported, str) else None)


def handle_request(job: QWebEngineUrlRequestJob) -> bool:
    """Answer a request with our scheme, if it's one of a running export.

    Return:
        Whether the request was taken care of.
    """
    path = job.requestUrl().path()
    if not path.startswith(EXPORT_PATH):
        return False
    token, _sep, rest = path.removeprefix(EXPORT_PATH).partition("/")
    export = _running.get(token)
    if export is None:
        return False
    export.handle_request(job, rest)
    return True
