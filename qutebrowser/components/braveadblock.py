# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Functions related to the Brave adblocker."""

import io
import re
import json
import time
import shutil
import hashlib
import base64
import binascii
import secrets
import logging
import pathlib
import functools
import dataclasses
from typing import Any, Optional, IO

from qutebrowser.qt.core import QUrl, QLocale, QObject

from qutebrowser.api import (
    hook,
    config,
    message,
    interceptor,
    apitypes,
    qtutils,
)
from qutebrowser.api.interceptor import ResourceType
from qutebrowser.components.utils import blockutils
from qutebrowser.utils import version  # FIXME: Move needed parts into api namespace?
from qutebrowser.utils import usertypes

try:
    import qute_adblock
except ImportError:
    qute_adblock = None  # type: ignore[assignment]

logger = logging.getLogger("network")
ad_blocker: Optional["BraveAdBlocker"] = None

# The scheme of the URLs requests are redirected to by $redirect rules, see
# BraveAdBlocker.take_redirect().
REDIRECT_SCHEME = "qute-adblock"
# How many redirects can be waiting to be requested. Usually, that happens
# right away.
_MAX_PENDING_REDIRECTS = 500
# The first part of the path of URLs with REDIRECT_SCHEME which frames request
# to get their rules, see browser/webengine/cosmetic.py. What follows is
# FRAME_TOKEN, and what the frame wants.
FRAME_PATH = "frame"
# Only known to our own JavaScript, so that pages can't ask for their rules.
FRAME_TOKEN = secrets.token_urlsafe(16)
# The settings (apart from content.blocking.enabled) the page needs to have
# turned on for its frames to get something.
_FRAME_SETTINGS = {
    "scriptlets": "content.blocking.adblock.scriptlets",
    "cosmetic": "content.blocking.adblock.hide_elements",
    "generic": "content.blocking.adblock.hide_elements",
}

# How many lists a single update gets via !#include directives at most.
_MAX_INCLUDES = 50

# The lists uBlock Origin adds for users of certain languages (from its
# assets.json), as language codes followed by the URL.
_REGIONAL_LISTS = [
    ("sq", "https://raw.githubusercontent.com/AnXh3L0/blocklist/master/albanian-easylist-addition/Albania.txt"),
    ("ar kab", "https://easylist-downloads.adblockplus.org/Liste_AR.txt"),
    ("bg mk", "https://stanev.org/abp/adblock_bg.txt"),
    ("ug zh", "https://filters.adtidy.org/extension/ublock/filters/224.txt"),
    ("cs sk", "https://raw.githubusercontent.com/tomasko126/easylistczechandslovak/master/filters.txt"),
    ("de dsb hsb lb rm", "https://easylist.to/easylistgermany/easylistgermany.txt"),
    ("et", "https://ubo-et.lepik.io/list.txt"),
    ("fi", "https://raw.githubusercontent.com/finnish-easylist-addition/finnish-easylist-addition/gh-pages/Finland_adb.txt"),
    ("ar br ff fr kab lb oc son", "https://filters.adtidy.org/extension/ublock/filters/16.txt"),
    ("el", "https://www.void.gr/kargig/void-gr-filters.txt"),
    ("bs hr sr", "https://raw.githubusercontent.com/DandelionSprout/adfilt/master/SerboCroatianList.txt"),
    ("hu", "https://cdn.jsdelivr.net/gh/hufilter/hufilter@gh-pages/hufilter-ublock.txt"),
    ("id ms", "https://raw.githubusercontent.com/ABPindo/indonesianadblockrules/master/subscriptions/abpindo.txt"),
    ("as bn gu hi kn ml mr ne pa sat si ta te", "https://easylist-downloads.adblockplus.org/indianlist.txt"),
    ("fa ps tg", "https://raw.githubusercontent.com/PersianBlocker/PersianBlocker/main/PersianBlocker.txt"),
    ("is", "https://raw.githubusercontent.com/brave/adblock-lists/master/custom/is.txt"),
    ("he", "https://raw.githubusercontent.com/easylist/EasyListHebrew/master/EasyListHebrew.txt"),
    ("fur it lij sc", "https://easylist-downloads.adblockplus.org/easylistitaly.txt"),
    ("ja", "https://filters.adtidy.org/extension/ublock/filters/7.txt"),
    ("ko", "https://cdn.jsdelivr.net/npm/@filteringdev/filterslists-ko@latest/dist/filterslist-uBlockOrigin-classic.txt"),
    ("lt", "https://raw.githubusercontent.com/EasyList-Lithuania/easylist_lithuania/master/easylistlithuania.txt"),
    ("lv", "https://raw.githubusercontent.com/Latvian-List/adblock-latvian/master/lists/latvian-list.txt"),
    ("mk", "https://raw.githubusercontent.com/DeepSpaceHarbor/Macedonian-adBlock-Filters/master/Filters"),
    ("af fy nl", "https://filters.adtidy.org/extension/ublock/filters/8.txt"),
    ("nb nn no da is", "https://raw.githubusercontent.com/DandelionSprout/adfilt/master/NorwegianList.txt"),
    ("szl pl", "https://raw.githubusercontent.com/MajkiIT/polish-ads-filter/master/polish-adblock-filters/adblock.txt"),
    ("szl pl", "https://hole.cert.pl/domains/v2/domains_ublock.txt"),
    ("ro", "https://raw.githubusercontent.com/tcptomato/ROad-Block/master/road-block-filters-light.txt"),
    ("be kk tt ru uz", "https://raw.githubusercontent.com/easylist/ruadlist/master/RuAdList-uBO.txt"),
    ("an ast ca cak es eu gl gn trs quz", "https://easylist-downloads.adblockplus.org/easylistspanish.txt"),
    ("an ast ca cak es eu gl gn trs pt quz", "https://filters.adtidy.org/extension/ublock/filters/9.txt"),
    ("sl", "https://raw.githubusercontent.com/betterwebleon/slovenian-list/master/filters.txt"),
    ("sv", "https://raw.githubusercontent.com/lassekongo83/Frellwits-filter-lists/master/Frellwits-Swedish-Filter.txt"),
    ("th", "https://raw.githubusercontent.com/easylist-thailand/easylist-thailand/master/subscription/easylist-thailand.txt"),
    ("tr", "https://filters.adtidy.org/extension/ublock/filters/13.txt"),
    ("uk", "https://filters.adtidy.org/extension/ublock/filters/23.txt"),
    ("vi", "https://raw.githubusercontent.com/abpvn/abpvn/master/filter/abpvn_ublock.txt"),
]

# What the engine ends the JavaScript for a page with: The scriptlets (which
# are functions defined before) being called, with strings as arguments.
_SCRIPTLET_CALLS_RE = re.compile(
    r"(?:try \{\n[^\n]*\n\} catch \( e \) \{ \}\n)+\s*\Z")
_SCRIPTLET_CALL_RE = re.compile(
    r"try \{\n([^\n(]+)\((.*)\)\n\} catch \( e \) \{ \}\n")

# How long to wait after startup until outdated lists are updated, and how
# often to check for outdated lists afterwards (in ms).
_AUTO_UPDATE_STARTUP_DELAY = 10 * 1000
_AUTO_UPDATE_CHECK_INTERVAL = 24 * 60 * 60 * 1000
# How old (in seconds) the lists need to be for getting them again when
# qutebrowser is started, so that starting it a couple of times in a row
# doesn't download them every time.
_STARTUP_UPDATE_MIN_AGE = 60 * 60


def _possibly_show_missing_dependency_warning() -> None:
    """Show a warning if the optional adblock dependency is not usable."""
    adblock_info = version.MODULE_INFO["qute_adblock"]

    if adblock_info.is_outdated():
        message.warning(
            f"Installed version {adblock_info.get_version()} of the "
            "'qute_adblock' dependency is too old. Minimum supported is "
            f"{adblock_info.min_version}."
        )
    elif not adblock_info.is_installed():
        message.warning(
            "The 'qute_adblock' dependency is not installed, ads are not blocked."
        )


_RESOURCE_TYPE_STRINGS = {
    ResourceType.main_frame: "main_frame",
    ResourceType.sub_frame: "sub_frame",
    ResourceType.stylesheet: "stylesheet",
    ResourceType.script: "script",
    ResourceType.image: "image",
    ResourceType.font_resource: "font",
    ResourceType.sub_resource: "sub_frame",
    ResourceType.object: "object",
    ResourceType.media: "media",
    ResourceType.worker: "other",
    ResourceType.shared_worker: "other",
    ResourceType.prefetch: "other",
    ResourceType.favicon: "image",
    ResourceType.xhr: "xhr",
    ResourceType.ping: "ping",
    ResourceType.service_worker: "other",
    ResourceType.csp_report: "csp_report",
    ResourceType.plugin_resource: "other",
    ResourceType.preload_main_frame: "other",
    ResourceType.preload_sub_frame: "other",
    ResourceType.websocket: "websocket",
    ResourceType.json: "other",
    ResourceType.unknown: "other",
    None: "",
}


def _resource_type_to_string(resource_type: ResourceType | None) -> str:
    return _RESOURCE_TYPE_STRINGS.get(resource_type, "other")


@dataclasses.dataclass
class CosmeticResources:

    """The cosmetic rules applying to a page.

    Attributes:
        hide_selectors: CSS selectors of elements to hide.
        procedural: Rules which need more than CSS: Those picking elements in
                    ways CSS can't (e.g. by their text), and those doing
                    something else than hiding them. Each is a dict with a
                    "selector" (a list of {"type": ..., "arg": ...} steps to
                    get the elements) and optionally an "action" (also with
                    "type" and "arg").
        exceptions: Selectors which must not be hidden on the page.
        generic: Whether rules which aren't specific to the page apply too.
    """

    hide_selectors: list[str]
    procedural: list[dict[str, Any]]
    exceptions: set[str]
    generic: bool


class BraveAdBlocker:

    """Manage blocked hosts based on Brave's adblocker.

    Attributes:
        _has_basedir: Whether a custom --basedir is set.
        _cache_path: The path of the adblock engine cache file
        _cache_lists_path: The path of the file with the lists the cache was
                           built from.
        _lists_dir: The directory with the text of each list, to fall back
                    to when a list can't be downloaded.
        _resources_path: The path of the file with the resources below.
        resources: The scriptlets and redirect resources of uBlock Origin
                   which rules can use (as JSON for the engine), None if we
                   didn't get them yet.
        resources_version: Changes whenever the resources do.
        _resource_export: What's getting the resources, if that's running.
        _engine: Brave ad-blocking engine.
        _cache_unusable: Whether the cache file exists, but can't be used.
        _update_running: Whether the block lists are being downloaded.
        _pending_redirects: The resources of redirected requests which
                            weren't requested yet, by the key in their URL.
        _auto_update_timers: The timers triggering automatic updates.
    """

    def __init__(self, *, data_dir: pathlib.Path, has_basedir: bool = False) -> None:
        self._has_basedir = has_basedir
        self._cache_path = data_dir / "adblock-cache.dat"
        self._cache_lists_path = data_dir / "adblock-cache-lists.json"
        self._lists_dir = data_dir / "adblock-lists"
        self._resources_path = data_dir / "adblock-resources.json"
        self.resources: str | None = None
        self.resources_version = 0
        self._resource_export: QObject | None = None
        self._cache_unusable = False
        self._update_running = False
        self._pending_redirects: dict[str, tuple[str, bytes]] = {}
        self._auto_update_timers: list[usertypes.Timer] = []
        self._engine = self._new_engine(qute_adblock.FilterSet())

    def _new_engine(
        self, filter_set: "qute_adblock.FilterSet"
    ) -> "qute_adblock.Engine":
        """Get an engine for the given filters, knowing the scriptlets."""
        engine = qute_adblock.Engine(filter_set)
        if self.resources is not None:
            engine.use_resources(self.resources)
        return engine

    def _use_resources(self, exported: str) -> bool:
        """Use the given resources (as JSON) from now on.

        Return:
            False if they are not usable.
        """
        try:
            if not json.loads(exported):
                return False
            self._engine.use_resources(exported)
        except ValueError as e:
            logger.debug("Unusable adblock resources: %s", e)
            return False
        self.resources = exported
        self.resources_version += 1
        return True

    def _read_resources(self) -> None:
        """Get the resources from when we last got them."""
        try:
            exported = self._resources_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as e:
            logger.error(f"Reading adblock resources failed: {e}")
            return
        if not self._use_resources(exported):
            logger.error("Reading adblock resources failed: Invalid data")

    def _resources_missing(self) -> bool:
        """Check whether we should have resources, but don't."""
        return (
            self.resources is None
            and config.val.content.blocking.adblock.ublock_url is not None
        )

    def _update_resources(self, *, quiet: bool) -> None:
        """Get the resources of uBlock Origin, to go with the lists."""
        url = config.val.content.blocking.adblock.ublock_url
        if url is None or self._resource_export is not None:
            return
        try:
            # pylint: disable=import-outside-toplevel
            from qutebrowser.browser.webengine import (
                adblockresources, webenginesettings)
        except ImportError:
            return
        if webenginesettings.default_profile is None:
            # Not initialized (yet)
            return

        export = adblockresources.ResourceExport(
            url, webenginesettings.default_profile)
        export.finished.connect(
            functools.partial(self._on_resources_exported, quiet=quiet))
        self._resource_export = export
        export.start()

    def _on_resources_exported(self, exported: str | None, quiet: bool) -> None:
        """Use the resources we got. If we didn't, we keep what we have."""
        if self._resource_export is not None:
            self._resource_export.deleteLater()
            self._resource_export = None

        if exported is None or not self._use_resources(exported):
            text = ("braveadblock: Getting the scriptlets of uBlock Origin "
                    "failed, keeping the existing ones.")
            if quiet:
                logger.warning(text)
            else:
                message.error(text)
            return

        try:
            self._resources_path.write_text(exported, encoding="utf-8")
        except OSError as e:
            # We still use them, but only until the next start.
            message.error(f"Writing adblock resources failed: {e}")
        text = "braveadblock: Scriptlets of uBlock Origin updated."
        if quiet:
            logger.info(text)
        else:
            message.info(text)

    def _check(
        self,
        request_url: QUrl,
        first_party_url: QUrl | None,
        resource_type: interceptor.ResourceType | None,
    ) -> Optional["qute_adblock.BlockerResult"]:
        """Ask the engine about the given request.

        Return:
            None if the request is to be left alone no matter what the lists
            say about it.
        """
        if first_party_url is not None and not first_party_url.isValid():
            first_party_url = None

        qtutils.ensure_valid(request_url)

        if request_url.scheme() == REDIRECT_SCHEME:
            # What we redirected a request to
            return None

        if not config.get("content.blocking.enabled", url=first_party_url):
            # Do nothing if adblocking is disabled for this site.
            return None

        try:
            result = self._engine.check_network_request(
                request_url.toString(),
                "" if first_party_url is None else first_party_url.toString(),
                _resource_type_to_string(resource_type),
            )
        except ValueError as e:
            logger.debug(
                "Not checking %s: %s", request_url.toDisplayString(), e)
            return None

        if not result.blocked and result.rewritten_url is None:
            if result.exception is not None:
                logger.debug(
                    "Excepting %s from being blocked",
                    request_url.toDisplayString(),
                )
            return result

        if blockutils.is_whitelisted_url(request_url):
            logger.debug(
                "Request to %s is whitelisted, thus left alone",
                request_url.toDisplayString(),
            )
            return None
        return result

    def _is_blocked(
        self,
        request_url: QUrl,
        first_party_url: QUrl | None = None,
        resource_type: interceptor.ResourceType | None = None,
    ) -> bool:
        """Check whether the given request is blocked."""
        result = self._check(request_url, first_party_url, resource_type)
        return result is not None and result.blocked

    def _cosmetic_url(self, url: QUrl, setting: str) -> str | None:
        """Get the URL to ask the engine about the cosmetic rules of a page.

        Return:
            None if the given setting (or blocking as a whole) is turned off
            for the page, or if it's not a web page.
        """
        if not url.isValid() or url.scheme() not in ["http", "https"]:
            return None
        if not (
            config.get("content.blocking.enabled", url=url)
            and config.get(setting, url=url)
        ):
            return None
        return url.toString()

    def cosmetic_resources(self, url: QUrl) -> CosmeticResources | None:
        """Get the cosmetic rules for the page with the given URL.

        Return:
            None if elements shouldn't be hidden on the page at all.
        """
        urlstr = self._cosmetic_url(url, "content.blocking.adblock.hide_elements")
        if urlstr is None:
            return None

        resources = self._engine.url_cosmetic_resources(urlstr)
        return CosmeticResources(
            hide_selectors=sorted(resources.hide_selectors),
            procedural=[
                json.loads(rule) for rule in sorted(resources.procedural_actions)
            ],
            exceptions=set(resources.exceptions),
            generic=not resources.generichide,
        )

    def scriptlets(self, url: QUrl) -> str | None:
        """Get the JavaScript the lists want to run on the page with the given URL.

        This is code from uBlock Origin ("scriptlets") which rules can call
        with arguments of their choice, e.g. to defuse an anti-adblock script.
        It needs to run in the world of the page, before the page's own
        scripts.

        Return:
            None if there is nothing to run.
        """
        urlstr = self._cosmetic_url(url, "content.blocking.adblock.scriptlets")
        if urlstr is None:
            return None
        return self._engine.url_cosmetic_resources(urlstr).injected_script or None

    def is_popup_blocked(self, url: QUrl, opener_url: QUrl) -> bool:
        """Check whether a page may open the given URL in a new tab or window.

        This is what $popup rules are about, e.g. for pages opening an ad
        when clicking anywhere.

        Args:
            url: The URL which is about to be loaded in the new tab.
            opener_url: The URL of the page which opened the tab.
        """
        if (
            not url.isValid()
            or not opener_url.isValid()
            or not config.get("content.blocking.enabled", url=opener_url)
            or blockutils.is_whitelisted_url(url)
        ):
            return False
        try:
            return self._engine.is_popup_blocked(
                url.toString(), opener_url.toString())
        except ValueError:
            return False

    def csp(self, url: QUrl, *, frame: bool = False) -> str | None:
        """Get what $csp rules add to the Content-Security-Policy of a page.

        Args:
            url: The URL of the page.
            frame: Whether this is about a frame inside of a page.

        Return:
            None if there is nothing to add.
        """
        if (
            not url.isValid()
            or url.scheme() not in ["http", "https"]
            or not config.get("content.blocking.enabled", url=url)
            or blockutils.is_whitelisted_url(url)
        ):
            return None
        urlstr = url.toString()
        try:
            return self._engine.csp_directives(
                urlstr, urlstr, "sub_frame" if frame else "main_frame")
        except ValueError:
            return None

    def scriptlet_calls(self, url: QUrl) -> list[list[str]]:
        """Get the scriptlets to run on the page with the given URL.

        This is what scriptlets() returns without the code of the scriptlets:
        For each of them the name of its function, followed by its arguments.
        """
        code = self.scriptlets(url)
        if code is None:
            return []
        tail = _SCRIPTLET_CALLS_RE.search(code)
        if tail is None:
            return []

        calls = []
        for name, args in _SCRIPTLET_CALL_RE.findall(tail.group()):
            try:
                parsed = json.loads(f"[{args}]")
            except ValueError:
                logger.debug("Unexpected scriptlet arguments: %s", args)
                continue
            if all(isinstance(arg, str) for arg in parsed):
                calls.append([name, *parsed])
        return calls

    def generic_hide_selectors(
        self, *, classes: list[str], ids: list[str], exceptions: set[str]
    ) -> list[str]:
        """Get the selectors to hide for the given classes and IDs.

        This covers the generic rules for a single class or ID, which aren't
        part of what cosmetic_resources() returns.
        """
        return self._engine.hidden_class_id_selectors(classes, ids, exceptions)

    def _redirect(self, info: interceptor.Request, data_url: str) -> bool:
        """Answer the given request with a resource of ours.

        Args:
            data_url: The resource like we get it from the engine.

        Return:
            Whether that was possible.
        """
        if info.resource_type == ResourceType.main_frame:
            # Would end up as the page shown.
            return False

        header, _sep, encoded = data_url.partition(";base64,")
        if not header.startswith("data:"):
            return False
        try:
            data = base64.b64decode(encoded, validate=True)
        except binascii.Error:
            return False

        key = secrets.token_urlsafe(16)
        try:
            info.redirect(QUrl(f"{REDIRECT_SCHEME}:{key}"))
        except interceptor.RedirectException as e:
            # e.g. a POST request
            logger.debug("Redirecting failed: %s", e)
            return False

        while len(self._pending_redirects) >= _MAX_PENDING_REDIRECTS:
            # The oldest one
            del self._pending_redirects[next(iter(self._pending_redirects))]
        self._pending_redirects[key] = (header.removeprefix("data:"), data)
        return True

    def take_redirect(self, url: QUrl) -> tuple[str, bytes] | None:
        """Get the MIME type and data to answer a redirected request with.

        The URL a request is redirected to only works for a single request.
        Otherwise, pages could request our resources on their own once they
        learned such a URL (which they can, e.g. via the "url" of the response
        fetch() gives them), in order to find out about the adblocker.

        Return:
            None if the URL is not (or not anymore) one of a redirect.
        """
        if url.scheme() != REDIRECT_SCHEME:
            return None
        return self._pending_redirects.pop(url.path(), None)

    def _filter_frame_request(self, info: interceptor.Request) -> None:
        """Block the request of a frame for its rules if the page has them off.

        What is turned on for the URL of the frame is checked when answering
        the request. Here we know the page the frame is part of.
        """
        setting = _FRAME_SETTINGS.get(info.request_url.path().rpartition("/")[2])
        page_url = info.first_party_url
        if (
            setting is None
            or page_url is None
            or not page_url.isValid()
            or not config.get("content.blocking.enabled", url=page_url)
            or not config.get(setting, url=page_url)
        ):
            info.block()

    def filter_request(self, info: interceptor.Request) -> None:
        """Block or redirect the given request, or strip tracking parameters."""
        if (
            info.request_url.scheme() == REDIRECT_SCHEME
            and info.request_url.path().startswith(f"{FRAME_PATH}/")
        ):
            self._filter_frame_request(info)
            return

        result = self._check(
            info.request_url, info.first_party_url, info.resource_type)
        if result is None:
            return

        if result.blocked:
            if result.redirect is not None and self._redirect(
                    info, result.redirect):
                logger.debug(
                    "Request to %s replaced by ad blocker.",
                    info.request_url.toDisplayString(),
                )
                return
            logger.debug(
                "Request to %s blocked by ad blocker.",
                info.request_url.toDisplayString(),
            )
            info.block()
        elif result.rewritten_url is not None:
            # A $removeparam rule
            new_url = QUrl(result.rewritten_url)
            logger.debug(
                "Request to %s rewritten to %s by ad blocker.",
                info.request_url.toDisplayString(),
                new_url.toDisplayString(),
            )
            try:
                info.redirect(new_url, ignore_unsupported=True)
            except interceptor.RedirectException as e:
                logger.debug("Rewriting failed: %s", e)

    def read_cache(self) -> None:
        """Initialize the adblocking engine from cache file."""
        try:
            cache_exists = self._cache_path.is_file()
        except OSError:
            logger.error("Failed to read adblock cache", exc_info=True)
            return

        self._read_resources()

        if cache_exists:
            logger.debug("Loading cached adblock data: %s", self._cache_path)
            try:
                self._engine.deserialize(self._cache_path.read_bytes())
            except qute_adblock.DeserializationError as e:
                # Either corrupted, or written by another version of the
                # engine (i.e. after an update).
                self._cache_unusable = True
                if self._lists_outdated():
                    logger.info(
                        f"Can't use the adblock filter data ({e}), getting "
                        "the lists again.")
                else:
                    message.error(
                        "Reading adblock filter data failed (corrupted data?). "
                        "Please run :adblock-update.")
            except OSError as e:
                message.error(f"Reading adblock filter data failed: {e}")
        elif (
            config.val.content.blocking.adblock.lists
            and not self._has_basedir
            and config.val.content.blocking.enabled
            and not config.val.content.blocking.adblock.update_interval
        ):
            message.info("Run :adblock-update to get adblock lists.")

    def _lists_outdated(self, *, startup: bool = False) -> bool:
        """Check whether the block lists are due for an automatic update.

        Args:
            startup: Whether qutebrowser was just started, which is when we
                     get the lists again even if they aren't that old yet.
        """
        interval = config.val.content.blocking.adblock.update_interval
        if (
            not interval
            or self._has_basedir
            or not config.val.content.blocking.adblock.lists
            or not config.val.content.blocking.enabled
        ):
            return False
        if self._cache_unusable or self._resources_missing():
            return True

        try:
            age = time.time() - self._cache_path.stat().st_mtime
        except FileNotFoundError:
            return True
        except OSError:
            logger.exception("Failed to get the age of the adblock cache")
            return False
        max_age = _STARTUP_UPDATE_MIN_AGE if startup else interval * 24 * 60 * 60
        return age >= max_age or self._cache_lists_changed()

    def _languages(self) -> set[str]:
        """Get the languages the user reads, as lower-case language codes."""
        tags = list(QLocale.system().uiLanguages())
        accepted = config.val.content.headers.accept_language
        if accepted:
            # e.g. "de-CH,de;q=0.9,en;q=0.8"
            tags += [part.partition(";")[0] for part in accepted.split(",")]
        languages = {
            re.split("[-_]", tag.strip())[0].lower() for tag in tags}
        languages.discard("")
        return languages

    def _list_urls(self) -> list[QUrl]:
        """Get the URLs of the block lists to use.

        Apart from the configured ones, those are the lists for the languages
        of the user, as sites in other languages than English are mostly
        covered by lists of their own.
        """
        urls = list(config.val.content.blocking.adblock.lists or [])
        if not urls or not config.val.content.blocking.adblock.regional_lists:
            return urls

        languages = self._languages()
        for codes, urlstr in _REGIONAL_LISTS:
            url = QUrl(urlstr)
            if languages.intersection(codes.split()) and url not in urls:
                urls.append(url)
        return urls

    def _configured_lists(self) -> dict[str, list[str]]:
        """Get the URLs of the block lists to use, and which ones we trust."""
        lists = [url.toString() for url in self._list_urls()]
        trusted = {
            url.toString()
            for url in config.val.content.blocking.adblock.trusted_lists or []
        }
        return {
            "lists": lists,
            "trusted": sorted(trusted.intersection(lists)),
        }

    def _cache_lists_changed(self) -> bool:
        """Check whether the cache was built from other lists than configured.

        This is the case after changing the settings, but also when their
        default changed with a new qutebrowser version.
        """
        try:
            cached = json.loads(self._cache_lists_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # A cache written before we started to keep track of its lists.
            return True
        except (OSError, ValueError):
            logger.exception("Failed to read the lists of the adblock cache")
            return False
        return cached != {**self._configured_lists(), "failed": []}

    def auto_update(self, *, startup: bool = False) -> None:
        """Update the block lists in the background if they are outdated.

        Args:
            startup: See _lists_outdated().
        """
        if self._update_running or not self._lists_outdated(startup=startup):
            return
        self.adblock_update(quiet=True)

    def start_auto_update(self) -> None:
        """Update the block lists soon, and then whenever they are outdated.

        This is called once when qutebrowser starts, not for every window.
        """
        startup_timer = usertypes.Timer(name='adblock-update-startup')
        startup_timer.setSingleShot(True)
        startup_timer.setInterval(_AUTO_UPDATE_STARTUP_DELAY)
        regular_timer = usertypes.Timer(name='adblock-update-regular')
        regular_timer.setInterval(_AUTO_UPDATE_CHECK_INTERVAL)
        self._auto_update_timers = [startup_timer, regular_timer]
        startup_timer.timeout.connect(
            functools.partial(self.auto_update, startup=True))
        regular_timer.timeout.connect(self.auto_update)
        for timer in self._auto_update_timers:
            timer.start()

    def adblock_update(self, *, quiet: bool = False) -> blockutils.BlocklistDownloads:
        """Update the adblock block lists.

        Args:
            quiet: Only log the outcome instead of showing messages, used for
                   automatic updates.
        """
        logger.info("Downloading adblock filter lists...")
        self._update_running = True
        # What the rules of the lists can use is updated along with them.
        self._update_resources(quiet=quiet)

        # By the URL of the list. More than one for a local directory, or a
        # list with other lists as a part of it.
        texts: dict[str, list[str]] = {}
        # The URLs of those other lists we're waiting for, with the URL of
        # the list they are a part of.
        includes: dict[str, str] = {}
        # Without messages for every list, there is one about the outcome.
        dl = blockutils.BlocklistDownloads(self._list_urls(), quiet=quiet)
        dl.list_downloaded.connect(
            functools.partial(self._on_download_finished, texts=texts,
                              includes=includes, seen_includes=set(),
                              downloads=dl)
        )
        dl.all_downloads_finished.connect(
            functools.partial(self._on_lists_downloaded, texts=texts,
                              includes=includes, downloads=dl,
                              lists=self._configured_lists(), quiet=quiet)
        )
        dl.initiate()
        return dl

    def _list_copy_path(self, url: str) -> pathlib.Path:
        """Get where we keep the text of the list with the given URL."""
        name = hashlib.sha256(url.encode("utf-8")).hexdigest()[:40]
        return self._lists_dir / f"{name}.txt"

    def _read_list_copy(self, url: str) -> str | None:
        """Get the text of a list from when we last could download it."""
        try:
            return self._list_copy_path(url).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            logger.exception("Failed to read the copy of an adblock list")
            return None

    def _write_list_copies(self, texts: dict[str, list[str]]) -> None:
        """Keep the texts of the given lists, and only those."""
        try:
            self._lists_dir.mkdir(exist_ok=True)
            keep = set()
            for url, parts in texts.items():
                path = self._list_copy_path(url)
                path.write_text("\n".join(parts), encoding="utf-8")
                keep.add(path)
            for path in self._lists_dir.iterdir():
                if path not in keep:
                    path.unlink()
        except OSError:
            # We just won't have them when a download fails.
            logger.exception("Failed to keep copies of the adblock lists")

    def _use_previous_lists(
        self,
        texts: dict[str, list[str]],
        includes: dict[str, str],
        lists: dict[str, list[str]],
        quiet: bool,
    ) -> list[str] | None:
        """Add what we got the last time for lists which could not be read.

        Return:
            The URLs of the lists which could not be read, None if that's all
            of them.
        """
        def warn(text: str) -> None:
            if quiet:
                logger.warning(text)
            else:
                message.error(text)

        # A list we only got a part of is as good as one we didn't get.
        for url in includes.values():
            texts.pop(url, None)
        failed = [url for url in lists["lists"] if url not in texts]
        if len(failed) == len(lists["lists"]):
            warn("braveadblock: None of the block lists could be read, "
                 "keeping the existing filters.")
            return None

        for url in failed:
            previous = self._read_list_copy(url)
            if previous is not None:
                texts[url] = [previous]
        warn(f"braveadblock: {len(failed)} block list(s) could not be read, "
             "using what we got for them the last time (if anything).")
        return failed

    def _on_lists_downloaded(
        self,
        done_count: int,
        texts: dict[str, list[str]],
        includes: dict[str, str],
        downloads: blockutils.BlocklistDownloads,
        lists: dict[str, list[str]],
        quiet: bool,
    ) -> None:
        """Install block lists after files have been downloaded.

        A list which could not be read is replaced by what we got for it the
        last time, so that a server being down doesn't leave us with less
        blocked than before. If none of them could be read (e.g. without a
        network connection), we keep what we have.
        """
        self._update_running = False

        failed: list[str] | None = []
        if downloads.failed_count:
            failed = self._use_previous_lists(texts, includes, lists, quiet)
            if failed is None:
                return

        filter_set = qute_adblock.FilterSet()
        for url in lists["lists"]:
            for text in texts.get(url, []):
                filter_set.add_filter_list(text, trusted=url in lists["trusted"])
        self._engine = self._new_engine(filter_set)

        self._write_list_copies(texts)
        try:
            self._cache_path.write_bytes(self._engine.serialize())
            # With lists which failed, we try again with the next automatic
            # update, no matter how old the cache is.
            self._cache_lists_path.write_text(
                json.dumps({**lists, "failed": failed}), encoding="utf-8")
        except OSError as e:
            # We still use the new filters, but only until the next start.
            message.error(f"Writing adblock filter data failed: {e}")
        else:
            self._cache_unusable = False
        text = f"braveadblock: Filters successfully read from {done_count} sources."
        if quiet:
            logger.info(text)
        else:
            message.info(text)

    def update_files(self) -> None:
        """Update files when the config changed."""
        if not config.val.content.blocking.adblock.lists:
            for path in [self._cache_path, self._cache_lists_path]:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:
                    logger.exception(
                        "Failed to remove adblock cache file: %s", e)
            shutil.rmtree(self._lists_dir, ignore_errors=True)

    def _on_download_finished(
        self,
        url: QUrl,
        fileobj: IO[bytes],
        texts: dict[str, list[str]],
        includes: dict[str, str],
        seen_includes: set[str],
        downloads: blockutils.BlocklistDownloads,
    ) -> None:
        """When a blocklist download finishes, remember its text.

        If the list wants other lists to be a part of it (!#include), those
        are downloaded too.

        Arguments:
            url: The URL of the list.
            fileobj: The finished download's contents.
            texts: Where to add the text.
            includes: The lists which are part of another one we are waiting
                      for, see adblock_update().
            seen_includes: All URLs which were ever in there.
            downloads: What to download more lists with.
        """
        urlstr = url.toString()
        # The list this is a part of, if it's not one of our lists.
        root = includes.pop(urlstr, urlstr)

        fileobj.seek(0)
        try:
            with io.TextIOWrapper(fileobj, encoding="utf-8") as text_io:
                text = text_io.read()
        except UnicodeDecodeError:
            message.info("braveadblock: Block list is not valid utf-8")
            return
        texts.setdefault(root, []).append(text)

        if url.isLocalFile() and pathlib.Path(url.toLocalFile()).is_dir():
            # We don't know which file of the directory this is.
            return
        for path in qute_adblock.includes(text):
            # Like uBlock Origin, only what's next to (or below) the list.
            relative = QUrl(path)
            if (
                not relative.isValid()
                or not relative.isRelative()
                or path.startswith("/")
                or ".." in path
            ):
                continue
            include = url.resolved(relative).toString()
            if include in seen_includes or len(seen_includes) >= _MAX_INCLUDES:
                continue
            seen_includes.add(include)
            includes[include] = root
            downloads.add_url(QUrl(include))


@hook.config_changed("content.blocking.adblock.lists")
def on_lists_changed() -> None:
    """Remove cached blocker from disk when blocklist changes."""
    if ad_blocker is not None:
        ad_blocker.update_files()


@hook.init()
def init(context: apitypes.InitContext) -> None:
    """Initialize the Brave ad blocker."""
    global ad_blocker

    adblock_info = version.MODULE_INFO["qute_adblock"]
    if not adblock_info.is_usable():
        # We want 'qute_adblock' to be an optional dependency. If the module
        # is not installed or is outdated, we simply keep the `ad_blocker`
        # global at `None`.
        _possibly_show_missing_dependency_warning()
        return

    ad_blocker = BraveAdBlocker(
        data_dir=context.data_dir, has_basedir=context.args.basedir is not None
    )
    ad_blocker.read_cache()
    ad_blocker.start_auto_update()
    interceptor.register(ad_blocker.filter_request)
