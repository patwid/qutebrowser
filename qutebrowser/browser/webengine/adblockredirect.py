# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Serving what the adblocker needs to hand to pages over a URL of its own.

Mainly, that's what `$redirect` rules of the adblock lists replace requests
with:

Instead of blocking e.g. the script of an ad network, such a rule has it
replaced by one which defines the same API without doing anything, so that the
page neither breaks nor notices.

Chromium refuses to redirect a request to a data: URL, so the request
interceptor redirects to a URL with a scheme of our own instead, which is
handled here. See BraveAdBlocker.take_redirect() for what makes sure pages
can't use those URLs on their own.

Apart from that, our JavaScript running in frames gets the rules for them
this way (see cosmetic.frame_response()), and so does the page getting the
resources of uBlock Origin for us (see adblockresources).
"""

from qutebrowser.qt.core import QBuffer, QIODevice, QByteArray, QUrl
from qutebrowser.qt.webenginecore import (QWebEngineUrlSchemeHandler,
                                          QWebEngineUrlRequestJob,
                                          QWebEngineUrlScheme,
                                          QWebEngineProfile)

from qutebrowser.browser.webengine import cosmetic, adblockresources
from qutebrowser.components import braveadblock
from qutebrowser.utils import log

_SCHEME = QByteArray(braveadblock.REDIRECT_SCHEME.encode('ascii'))


class AdblockRedirectHandler(QWebEngineUrlSchemeHandler):

    """Handle requests the adblocker redirected to its own resources."""

    def install(self, profile: QWebEngineProfile) -> None:
        """Install the handler on the given profile."""
        profile.installUrlSchemeHandler(_SCHEME, self)

    def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:
        """Answer a request with the resource it was redirected to."""
        if job.requestMethod() == b'GET' and adblockresources.handle_request(job):
            return

        blocker = braveadblock.ad_blocker
        resource = None
        if blocker is not None and job.requestMethod() == b'GET':
            url = job.requestUrl()
            resource = blocker.take_redirect(url)
            if resource is None:
                # QUrl("null") for an opaque origin
                rules = cosmetic.frame_response(url, QUrl(job.initiator()))
                if rules is not None:
                    resource = ('application/json', rules)

        if resource is None:
            log.network.debug(
                "Denying request for unknown adblock resource from "
                f"{job.initiator().toDisplayString()}")
            job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
            return

        mimetype, data = resource
        # Like for the request we replace, which is usually cross-origin.
        job.setAdditionalResponseHeaders({
            QByteArray(b'Access-Control-Allow-Origin'): QByteArray(b'*'),
        })
        # See QuteSchemeHandler for why we don't pass the data to QBuffer().
        # The job owns it, so that it goes away once it was read.
        buf = QBuffer(parent=job)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        buf.write(data)
        buf.seek(0)
        buf.close()
        job.reply(mimetype.encode('ascii'), buf)


def init() -> None:
    """Register our scheme.

    Note this needs to be called early, before constructing any QtWebEngine
    classes.
    """
    assert not QWebEngineUrlScheme.schemeByName(_SCHEME).name()
    scheme = QWebEngineUrlScheme(_SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Path)
    scheme.setFlags(
        # Usable by https pages
        QWebEngineUrlScheme.Flag.SecureScheme |
        # ... as the target of a redirect of fetch() or an XMLHttpRequest
        QWebEngineUrlScheme.Flag.CorsEnabled |
        QWebEngineUrlScheme.Flag.FetchApiAllowed |
        # ... no matter where the page allows to load resources from.
        QWebEngineUrlScheme.Flag.ContentSecurityPolicyIgnored)
    QWebEngineUrlScheme.registerScheme(scheme)
