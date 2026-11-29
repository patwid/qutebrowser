# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import json
import pathlib
import logging
import textwrap
import csv
from collections.abc import Iterable

from qutebrowser.qt.core import QUrl

import pytest

from qutebrowser.api import interceptor
from qutebrowser.api.interceptor import ResourceType
from qutebrowser.components import braveadblock
from qutebrowser.components.utils import blockutils
from qutebrowser.utils import usertypes, urlmatch
from helpers import testutils

pytestmark = pytest.mark.usefixtures("qapp")

OKAY_URLS = [
    (
        "https://qutebrowser.org/icons/qutebrowser.svg",
        "https://qutebrowser.org",
        ResourceType.image,
    ),
    (
        "https://qutebrowser.org/doc/img/main.png",
        "https://qutebrowser.org",
        ResourceType.image,
    ),
    (
        "https://qutebrowser.org/media/font.css",
        "https://qutebrowser.org",
        ResourceType.stylesheet,
    ),
    (
        "https://www.ruv.is/sites/default/files/styles/2000x1125/public/fr_20180719_091367_1.jpg?itok=0zTNSKKS&timestamp=1561275315",
        "https://www.ruv.is/frett/2020/04/23/today-is-the-first-day-of-summer",
        ResourceType.image,
    ),
    ("https://easylist.to/easylist/easylist.txt", None, ResourceType.main_frame),
    ("https://easylist.to/easylist/easyprivacy.txt", None, ResourceType.main_frame),
]

NOT_OKAY_URLS = [
    (
        "https://pagead2.googlesyndication.com/pcs/activeview?xai=AKAOjsvBN5MuZsVQyE7HD18bD-JjK589TD3zkugwCoLE2C5nP26WFNCQb8WwxzZTelPEHwwnhaOCsGxYc8WeFgYZLReqLYl8r9BtAQ6r83OHa04&sig=Cg0ArKJSzKMgXuVbXAD1EAE&adk=1473563476&tt=-1&bs=1431%2C473&mtos=120250,120250,120250,120250,120250&tos=120250,0,0,0,0&p=60,352,150,1080&mcvt=120250&rs=0&ht=0&tfs=5491&tls=125682&mc=1&lte=0&bas=0&bac=0&if=1&met=ie&avms=nio&exg=1&md=2&btr=0&lm=2&rst=1587887205533&dlt=226&rpt=1849&isd=0&msd=0&ext&xdi=0&ps=1431%2C7860&ss=1440%2C810&pt=-1&bin=4&deb=1-0-0-1192-5-1191-1191-0-0-0&tvt=125678&is=728%2C90&iframe_loc=https%3A%2F%2Ftpc.googlesyndication.com%2Fsafeframe%2F1-0-37%2Fhtml%2Fcontainer.html&r=u&id=osdtos&vs=4&uc=1192&upc=1&tgt=DIV&cl=1&cec=1&wf=0&cac=1&cd=0x0&itpl=19&v=20200422",
        "https://google.com",
        ResourceType.image,
    ),
    (
        "https://e.deployads.com/e/myanimelist.net",
        "https://myanimelist.net",
        ResourceType.xhr,
    ),
    (
        "https://c.amazon-adsystem.com/aax2/apstag.js",
        "https://www.reddit.com",
        ResourceType.script,
    ),
    (
        "https://c.aaxads.com/aax.js?pub=AAX763KC6&hst=www.reddit.com&ver=1.2",
        "https://www.reddit.com",
        ResourceType.script,
    ),
    (
        "https://pixel.mathtag.com/sync/img/?mt_exid=10009&mt_exuid=&mm_bnc&mm_bct&UUID=c7b65ea6-76cc-4700-b0c7-6dbcd10820ed",
        "https://damndelicious.net/2019/04/03/easy-slow-cooker-chili/",
        ResourceType.image,
    ),
]


# Requests which older versions of the engine blocked by mistake.
BUGGY_URLS = [
    # https://github.com/brave/adblock-rust/issues/146
    ("https://example.org/example.png", None, ResourceType.image),
    # https://github.com/qutebrowser/qutebrowser/issues/6000
    (
        "https://wikimedia.org/api/rest_v1/media/math/render/svg/57f8",
        "file:///home/user/src/qutebrowser/reproc.html",
        ResourceType.image,
    ),
]


def run_function_on_dataset(given_function):
    """Run the given function on a bunch of urls.

    In the data folder, we have a file called `adblock_dataset.tsv`, which
    contains tuples of (url, source_url, type) in each line. We give these
    to values to the given function, row by row.
    """
    dataset = testutils.adblock_dataset_tsv()
    reader = csv.DictReader(dataset, delimiter="\t")
    for row in reader:
        url = QUrl(row["url"])
        source_url = QUrl(row["source_url"])
        resource_type = ResourceType[row["type"]]
        given_function(url, source_url, resource_type)


def assert_none_blocked(ad_blocker):
    assert_urls(ad_blocker, NOT_OKAY_URLS + OKAY_URLS, False)

    def assert_not_blocked(url, source_url, resource_type):
        assert not ad_blocker._is_blocked(url, source_url, resource_type)

    run_function_on_dataset(assert_not_blocked)


@pytest.fixture
def blocklist_invalid_utf8(tmp_path):
    dest_path = tmp_path / "invalid_utf8.txt"
    dest_path.write_bytes(b"invalidutf8\xa0")
    return QUrl.fromLocalFile(str(dest_path)).toString()


@pytest.fixture
def easylist_easyprivacy_both(tmp_path):
    """Put easyprivacy and easylist blocklists into a tempdir.

    Copy the easyprivacy and easylist blocklists into a temporary directory,
    then return both a list containing `file://` urls, and the residing dir.
    """
    bl_dst_dir = tmp_path / "blocklists"
    bl_dst_dir.mkdir()
    urls = []
    for blocklist, filename in [
        (testutils.easylist_txt(), "easylist.txt"),
        (testutils.easyprivacy_txt(), "easyprivacy.txt"),
    ]:
        bl_dst_path = bl_dst_dir / filename
        bl_dst_path.write_text("\n".join(list(blocklist)), encoding="utf-8")
        assert bl_dst_path.is_file()
        urls.append(QUrl.fromLocalFile(str(bl_dst_path)).toString())
    return urls, bl_dst_dir


@pytest.fixture
def empty_dir(tmp_path):
    empty_dir_path = tmp_path / "empty_dir"
    empty_dir_path.mkdir()
    return empty_dir_path


@pytest.fixture
def easylist_easyprivacy(easylist_easyprivacy_both):
    """The first return value of `easylist_easyprivacy_both`."""
    return easylist_easyprivacy_both[0]


@pytest.fixture
def ad_blocker(config_stub, data_tmpdir):
    # Otherwise it would depend on the system which lists we try to get.
    config_stub.val.content.blocking.adblock.regional_lists = False
    # ... and we'd need a browser to get the resources of uBlock Origin.
    config_stub.val.content.blocking.adblock.ublock_url = None
    pytest.importorskip("qute_adblock")
    blocker = braveadblock.BraveAdBlocker(data_dir=pathlib.Path(str(data_tmpdir)))
    blocker._resources_path.write_text(
        testutils.adblock_resources(), encoding="utf-8")
    blocker._read_resources()
    assert blocker.resources is not None
    return blocker


def assert_only_one_success_message(messages):
    expected_msg = "braveadblock: Filters successfully read"
    assert len([m for m in messages if m.startswith(expected_msg)]) == 1


def assert_urls(
    ad_blocker: braveadblock.BraveAdBlocker,
    urls: Iterable[tuple[str, str, ResourceType]],
    should_be_blocked: bool,
) -> None:
    for (str_url, source_str_url, request_type) in urls:
        url = QUrl(str_url)
        source_url = QUrl(source_str_url)
        is_blocked = ad_blocker._is_blocked(url, source_url, request_type)
        assert is_blocked == should_be_blocked


@pytest.mark.parametrize("blocking_enabled", [True, False])
def test_blocking_enabled(
    config_stub,
    easylist_easyprivacy,
    caplog,
    ad_blocker,
    blocking_enabled,
):
    """Tests that the ads are blocked when the adblocker is enabled, and vice versa."""
    config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
    config_stub.val.content.blocking.enabled = blocking_enabled

    downloads = ad_blocker.adblock_update()
    while downloads._in_progress:
        current_download = downloads._in_progress[0]
        with caplog.at_level(logging.ERROR):
            current_download.successful = True
            current_download.finished.emit()
    assert_urls(ad_blocker, NOT_OKAY_URLS, blocking_enabled)
    assert_urls(ad_blocker, OKAY_URLS, False)


def test_adblock_cache(config_stub, easylist_easyprivacy, caplog, ad_blocker):
    config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
    config_stub.val.content.blocking.enabled = True

    for i in range(3):
        print("At cache test iteration {}".format(i))
        # Trying to read the cache before calling the update command should return
        # a log message.
        with caplog.at_level(logging.INFO):
            ad_blocker.read_cache()
        caplog.messages[-1].startswith(
            "Run :brave-adblock-update to get adblock lists."
        )

        if i == 0:
            # We haven't initialized the ad blocker yet, so we shouldn't be blocking
            # anything.
            assert_none_blocked(ad_blocker)

        # Now we initialize the adblocker.
        downloads = ad_blocker.adblock_update()
        while downloads._in_progress:
            current_download = downloads._in_progress[0]
            with caplog.at_level(logging.ERROR):
                current_download.successful = True
                current_download.finished.emit()

        # After initializing the the adblocker, we should start seeing ads
        # blocked.
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert_urls(ad_blocker, OKAY_URLS, False)

        # After reading the cache, we should still be seeing ads blocked.
        ad_blocker.read_cache()
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert_urls(ad_blocker, OKAY_URLS, False)

        # Now we remove the cache file and try all over again...
        ad_blocker._cache_path.unlink()


def test_invalid_utf8(ad_blocker, config_stub, blocklist_invalid_utf8, caplog):
    """Test that the adblocker handles invalid utf-8 correctly."""
    config_stub.val.content.blocking.adblock.lists = [blocklist_invalid_utf8]
    config_stub.val.content.blocking.enabled = True

    with caplog.at_level(logging.INFO):
        ad_blocker.adblock_update()
    expected = "braveadblock: Block list is not valid utf-8"
    assert caplog.messages[-2].startswith(expected)


def test_config_changed(ad_blocker, config_stub, easylist_easyprivacy, caplog):
    """Ensure blocked-hosts resets if host-block-list is changed to None."""
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.whitelist = None

    for _ in range(2):
        # We should be blocking like normal, since the block lists are set to
        # easylist and easyprivacy.
        config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
        downloads = ad_blocker.adblock_update()
        while downloads._in_progress:
            current_download = downloads._in_progress[0]
            with caplog.at_level(logging.ERROR):
                current_download.successful = True
                current_download.finished.emit()
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert_urls(ad_blocker, OKAY_URLS, False)

        # After setting the ad blocking lists to None, the ads should still be
        # blocked, since we haven't run `:brave-adblock-update`.
        config_stub.val.content.blocking.adblock.lists = None
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert_urls(ad_blocker, OKAY_URLS, False)

        # After updating the adblocker, nothing should be blocked, since we set
        # the blocklist to None.
        downloads = ad_blocker.adblock_update()
        while downloads._in_progress:
            current_download = downloads._in_progress[0]
            with caplog.at_level(logging.ERROR):
                current_download.successful = True
                current_download.finished.emit()
        assert_none_blocked(ad_blocker)


def test_whitelist_on_dataset(config_stub, easylist_easyprivacy):
    config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.whitelist = None

    def assert_whitelisted(url, source_url, resource_type):
        config_stub.val.content.blocking.whitelist = None
        assert not blockutils.is_whitelisted_url(url)
        config_stub.val.content.blocking.whitelist = []
        assert not blockutils.is_whitelisted_url(url)
        whitelist_url = url.toString(QUrl.UrlFormattingOption.RemovePath) + "/*"
        config_stub.val.content.blocking.whitelist = [whitelist_url]
        assert blockutils.is_whitelisted_url(url)

    run_function_on_dataset(assert_whitelisted)


def test_update_easylist_easyprivacy_directory(
    ad_blocker, config_stub, easylist_easyprivacy_both, caplog
):
    # This directory should contain two text files, one for easylist, another
    # for easyprivacy.
    lists_directory = easylist_easyprivacy_both[1]

    config_stub.val.content.blocking.adblock.lists = [
        QUrl.fromLocalFile(str(lists_directory)).toString()
    ]
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.whitelist = None

    with caplog.at_level(logging.INFO):
        ad_blocker.adblock_update()
        assert_only_one_success_message(caplog.messages)
        assert (
            caplog.messages[-1]
            == "braveadblock: Filters successfully read from 2 sources."
        )
    assert_urls(ad_blocker, NOT_OKAY_URLS, True)
    assert_urls(ad_blocker, OKAY_URLS, False)


def test_update_empty_directory_blocklist(ad_blocker, config_stub, empty_dir, caplog):
    tmpdir_url = QUrl.fromLocalFile(str(empty_dir)).toString()
    config_stub.val.content.blocking.adblock.lists = [tmpdir_url]
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.whitelist = None

    # The temporary directory we created should be empty
    assert len(list(empty_dir.iterdir())) == 0

    with caplog.at_level(logging.INFO):
        ad_blocker.adblock_update()
        assert_only_one_success_message(caplog.messages)
        assert (
            caplog.messages[-1]
            == "braveadblock: Filters successfully read from 0 sources."
        )

    # There are no filters, so no ads should be blocked.
    assert_none_blocked(ad_blocker)


@pytest.mark.parametrize('url_str, source_url_str, resource_type', BUGGY_URLS)
def test_buggy_urls(ad_blocker, config_stub, easylist_easyprivacy,
                    url_str, source_url_str, resource_type):
    """Make sure requests without a (usable) page they come from are fine."""
    config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
    ad_blocker.adblock_update()

    url = QUrl(url_str)
    assert url.isValid()
    if source_url_str is None:
        source_url = None
    else:
        source_url = QUrl(source_url_str)
        assert source_url.isValid()

    assert not ad_blocker._is_blocked(url, source_url, resource_type)


def test_corrupt_cache_handling(ad_blocker, config_stub, message_mock, caplog):
    """Without automatic updates, the user is told to update."""
    config_stub.val.content.blocking.adblock.update_interval = 0
    ad_blocker._cache_path.write_text("blablub")

    with caplog.at_level(logging.ERROR):
        ad_blocker.read_cache()

    msg = message_mock.getmsg(usertypes.MessageLevel.error)
    assert msg.text == (
        "Reading adblock filter data failed (corrupted data?). "
        "Please run :adblock-update.")


def test_corrupt_cache_auto_update(ad_blocker, config_stub, easylist_easyprivacy,
                                   message_mock):
    """An unusable cache (e.g. of an older engine) is replaced on its own."""
    config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
    config_stub.val.content.blocking.adblock.update_interval = 4
    ad_blocker._cache_path.write_text("blablub")

    ad_blocker.read_cache()
    assert not message_mock.messages

    # Despite the file being new
    ad_blocker.auto_update()
    assert_urls(ad_blocker, NOT_OKAY_URLS, True)
    assert ad_blocker._cache_path.read_bytes() != b"blablub"

    mtime = ad_blocker._cache_path.stat().st_mtime
    ad_blocker.auto_update()
    assert ad_blocker._cache_path.stat().st_mtime == mtime


class FakeRequest(interceptor.Request):

    """A request remembering where it was redirected to."""

    def __init__(self, url, first_party_url="https://example.com/",
                 resource_type=ResourceType.xhr, redirectable=True):
        super().__init__(
            first_party_url=QUrl(first_party_url),
            request_url=QUrl(url),
            resource_type=resource_type,
        )
        self.redirected_to = None
        self._redirectable = redirectable

    def redirect(self, url, *, ignore_unsupported=False):
        if not self._redirectable:
            if ignore_unsupported:
                return
            raise interceptor.RedirectException("Not redirectable")
        self.redirected_to = url


class TestFilterRequest:

    """Test what happens to requests."""

    RULES = """
        ||ads.example^
        ||tracker.example^$removeparam=utm_source
        $removeparam=fbclid
        ||gpt.example/gpt.js$script,redirect=googletagservices_gpt.js
        ||gpt.example/pixel$redirect=1x1.gif
        ||gpt.example/page$document,redirect=noop.html
        ||gpt.example/unknown.js$script,redirect=no-such-resource.js
        ||csp.example^$csp=worker-src 'none'
        ||popads.example^$popup
        ||partner.example^$popup,domain=shop.example
        ||tracker.example/out^$popup,third-party
        @@||popads.example/allowed^$popup
        ||csp.example/strict/$csp=script-src 'self'
        @@||csp.example/allowed/$csp
    """

    @pytest.fixture(autouse=True)
    def rules(self, ad_blocker, config_stub, tmp_path):
        path = tmp_path / "rules.txt"
        path.write_text(textwrap.dedent(self.RULES), encoding="utf-8")
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString()]
        config_stub.val.content.blocking.enabled = True
        config_stub.val.content.blocking.whitelist = None
        ad_blocker.adblock_update(quiet=True)

    def test_blocked(self, ad_blocker):
        request = FakeRequest("https://ads.example/ad.js?fbclid=1")
        ad_blocker.filter_request(request)
        assert request.is_blocked
        assert request.redirected_to is None

    def test_untouched(self, ad_blocker):
        request = FakeRequest("https://tracker.example/api?page=2")
        ad_blocker.filter_request(request)
        assert not request.is_blocked
        assert request.redirected_to is None

    @pytest.mark.parametrize("url, expected", [
        ("https://tracker.example/api?utm_source=x&page=2",
         "https://tracker.example/api?page=2"),
        ("https://tracker.example/api?fbclid=1&utm_source=x",
         "https://tracker.example/api"),
        ("https://other.example/?page=2&fbclid=1",
         "https://other.example/?page=2"),
    ])
    def test_removeparam(self, ad_blocker, url, expected):
        request = FakeRequest(url)
        ad_blocker.filter_request(request)
        assert not request.is_blocked
        assert request.redirected_to == QUrl(expected)

    def test_removeparam_main_frame(self, ad_blocker):
        url = "https://other.example/?page=2&fbclid=1"
        request = FakeRequest(
            url, first_party_url=url, resource_type=ResourceType.main_frame)
        ad_blocker.filter_request(request)
        assert request.redirected_to == QUrl("https://other.example/?page=2")

    def test_removeparam_unsupported(self, ad_blocker):
        """A request which can't be redirected (e.g. a POST) is left alone."""
        request = FakeRequest(
            "https://other.example/?fbclid=1", redirectable=False)
        ad_blocker.filter_request(request)
        assert not request.is_blocked

    def test_redirect(self, ad_blocker):
        """A $redirect rule replaces the request by a resource of ours."""
        request = FakeRequest(
            "https://gpt.example/gpt.js", resource_type=ResourceType.script)
        ad_blocker.filter_request(request)
        assert not request.is_blocked

        url = request.redirected_to
        assert url.scheme() == braveadblock.REDIRECT_SCHEME
        mimetype, data = ad_blocker.take_redirect(url)
        assert mimetype == "application/javascript"
        assert b"googletag" in data

        # The URL only works once
        assert ad_blocker.take_redirect(url) is None

    def test_redirect_unique(self, ad_blocker):
        urls = set()
        for _ in range(2):
            request = FakeRequest("https://gpt.example/pixel",
                                  resource_type=ResourceType.image)
            ad_blocker.filter_request(request)
            urls.add(request.redirected_to)
        assert len(urls) == 2
        for url in urls:
            mimetype, data = ad_blocker.take_redirect(url)
            assert mimetype == "image/gif"
            assert data.startswith(b"GIF89a")

    @pytest.mark.parametrize("url, kwargs", [
        # Can't be redirected (e.g. a POST)
        ("https://gpt.example/pixel", {"redirectable": False}),
        # Would be shown as the page
        ("https://gpt.example/page",
         {"resource_type": ResourceType.main_frame}),
        ("https://gpt.example/unknown.js",
         {"resource_type": ResourceType.script}),
    ])
    def test_redirect_impossible(self, ad_blocker, url, kwargs):
        """If we can't redirect a request, it's blocked."""
        request = FakeRequest(url, **kwargs)
        ad_blocker.filter_request(request)
        assert request.is_blocked
        assert request.redirected_to is None
        assert not ad_blocker._pending_redirects

    def test_redirect_pending_limit(self, ad_blocker, monkeypatch):
        monkeypatch.setattr(braveadblock, "_MAX_PENDING_REDIRECTS", 2)
        urls = []
        for _ in range(3):
            request = FakeRequest("https://gpt.example/pixel")
            ad_blocker.filter_request(request)
            urls.append(request.redirected_to)
        assert ad_blocker.take_redirect(urls[0]) is None
        assert ad_blocker.take_redirect(urls[1]) is not None
        assert ad_blocker.take_redirect(urls[2]) is not None

    @pytest.mark.parametrize("url", [
        "https://example.com/x", "qute-adblock:nope", "qute-adblock:"])
    def test_take_redirect_unknown(self, ad_blocker, url):
        assert ad_blocker.take_redirect(QUrl(url)) is None

    @pytest.mark.parametrize("what, setting", [
        ("scriptlets", "scriptlets"),
        ("cosmetic", "hide_elements"),
        ("generic", "hide_elements"),
    ])
    def test_frame_request(self, ad_blocker, config_stub, what, setting):
        """Frames only get their rules if the page has them turned on."""
        url = (f"qute-adblock:{braveadblock.FRAME_PATH}/"
               f"{braveadblock.FRAME_TOKEN}/{what}?x")
        request = FakeRequest(url)
        ad_blocker.filter_request(request)
        assert not request.is_blocked

        config_stub.set_str(f"content.blocking.adblock.{setting}", "false",
                            pattern=urlmatch.UrlPattern("*://example.com/*"))
        request = FakeRequest(url)
        ad_blocker.filter_request(request)
        assert request.is_blocked

        request = FakeRequest(url, first_party_url="https://example.org/")
        ad_blocker.filter_request(request)
        assert not request.is_blocked

    @pytest.mark.parametrize("kwargs", [
        {"path": "frame/x/unknown"},
        {"first_party_url": ""},
        {"enabled": False},
    ])
    def test_frame_request_denied(self, ad_blocker, config_stub, kwargs):
        config_stub.val.content.blocking.enabled = kwargs.get("enabled", True)
        request = FakeRequest(
            "qute-adblock:" + kwargs.get("path", "frame/x/scriptlets"),
            first_party_url=kwargs.get(
                "first_party_url", "https://example.com/"))
        ad_blocker.filter_request(request)
        assert request.is_blocked

    @pytest.mark.parametrize("url, opener, blocked", [
        ("https://popads.example/ad", "https://example.com/", True),
        ("https://sub.popads.example/ad", "https://example.com/", True),
        ("https://popads.example/allowed", "https://example.com/", False),
        ("https://partner.example/", "https://shop.example/cart", True),
        ("https://partner.example/", "https://example.com/", False),
        ("https://tracker.example/out", "https://example.com/", True),
        ("https://tracker.example/out", "https://tracker.example/", False),
        # Rules about requests are not about popups
        ("https://ads.example/", "https://example.com/", False),
        ("https://example.org/", "https://example.com/", False),
        ("https://popads.example/ad", "", False),
        ("", "https://example.com/", False),
    ])
    def test_popup(self, ad_blocker, url, opener, blocked):
        assert ad_blocker.is_popup_blocked(QUrl(url), QUrl(opener)) == blocked

    def test_popup_rules_not_for_requests(self, ad_blocker):
        """A $popup rule doesn't block what a page requests."""
        request = FakeRequest("https://popads.example/ad.js",
                              resource_type=ResourceType.script)
        ad_blocker.filter_request(request)
        assert not request.is_blocked

    def test_popup_disabled(self, ad_blocker, config_stub):
        url = QUrl("https://popads.example/ad")
        opener = QUrl("https://example.com/")
        config_stub.val.content.blocking.whitelist = ["*://popads.example/*"]
        assert not ad_blocker.is_popup_blocked(url, opener)

        config_stub.val.content.blocking.whitelist = None
        config_stub.set_str("content.blocking.enabled", "false",
                            pattern=urlmatch.UrlPattern("*://example.com/*"))
        assert not ad_blocker.is_popup_blocked(url, opener)
        assert ad_blocker.is_popup_blocked(url, QUrl("https://example.org/"))

    @pytest.mark.parametrize("keep", [5, 20, 40, 0.5, 0.99])
    def test_truncated_cache(self, ad_blocker, data_tmpdir, config_stub,
                             message_mock, caplog, keep):
        """A cache we only have a part of is not used at all."""
        config_stub.val.content.blocking.adblock.update_interval = 0
        data = ad_blocker._cache_path.read_bytes()
        size = int(len(data) * keep) if keep < 1 else keep
        ad_blocker._cache_path.write_bytes(data[:size])

        new_blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(data_tmpdir)))
        with caplog.at_level(logging.ERROR):
            new_blocker.read_cache()
        msg = message_mock.getmsg(usertypes.MessageLevel.error)
        assert msg.text.startswith("Reading adblock filter data failed")
        assert not new_blocker._is_blocked(
            QUrl("https://ads.example/ad.js"), QUrl("https://example.com/"),
            ResourceType.script)
        assert not new_blocker.is_popup_blocked(
            QUrl("https://popads.example/ad"), QUrl("https://example.com/"))

    def test_popup_from_cache(self, ad_blocker, data_tmpdir):
        new_blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(data_tmpdir)))
        new_blocker.read_cache()
        assert new_blocker.is_popup_blocked(
            QUrl("https://popads.example/ad"), QUrl("https://example.com/"))
        assert new_blocker._is_blocked(
            QUrl("https://ads.example/ad.js"), QUrl("https://example.com/"),
            ResourceType.script)

    @pytest.mark.parametrize("frame", [True, False])
    def test_csp(self, ad_blocker, frame):
        url = QUrl("https://csp.example/page")
        assert ad_blocker.csp(url, frame=frame) == "worker-src 'none'"

        policy = ad_blocker.csp(
            QUrl("https://csp.example/strict/page"), frame=frame)
        assert sorted(policy.split(",")) == [
            "script-src 'self'", "worker-src 'none'"]

    @pytest.mark.parametrize("url", [
        "https://csp.example/allowed/page",  # excepted
        "https://ads.example/",  # blocked, but nothing to add
        "https://example.com/",
        "file:///tmp/csp.example/page.html",
        "qute://version",
        "null",
        "",
    ])
    def test_no_csp(self, ad_blocker, url):
        assert ad_blocker.csp(QUrl(url)) is None

    def test_csp_disabled(self, ad_blocker, config_stub):
        url = QUrl("https://csp.example/page")
        config_stub.val.content.blocking.whitelist = ["*://csp.example/*"]
        assert ad_blocker.csp(url) is None

        config_stub.val.content.blocking.whitelist = None
        config_stub.val.content.blocking.enabled = False
        assert ad_blocker.csp(url) is None

    def test_redirected_request_untouched(self, ad_blocker):
        """The request we redirected to isn't filtered again."""
        request = FakeRequest("qute-adblock:ads.example")
        ad_blocker.filter_request(request)
        assert not request.is_blocked

    @pytest.mark.parametrize("url", [
        "https://ads.example/ad.js", "https://other.example/?fbclid=1"])
    def test_whitelisted(self, ad_blocker, config_stub, url):
        config_stub.val.content.blocking.whitelist = [
            "*://ads.example/*", "*://other.example/*"]
        request = FakeRequest(url)
        ad_blocker.filter_request(request)
        assert not request.is_blocked
        assert request.redirected_to is None

    def test_disabled(self, ad_blocker, config_stub):
        config_stub.val.content.blocking.enabled = False
        request = FakeRequest("https://other.example/?fbclid=1")
        ad_blocker.filter_request(request)
        assert request.redirected_to is None


class TestAutoUpdate:

    """Test updating outdated block lists in the background."""

    DAY = 24 * 60 * 60

    @pytest.fixture(autouse=True)
    def lists(self, config_stub, easylist_easyprivacy):
        config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
        config_stub.val.content.blocking.enabled = True
        config_stub.val.content.blocking.adblock.update_interval = 4

    def _set_cache_age(self, ad_blocker, days):
        mtime = ad_blocker._cache_path.stat().st_mtime - days * self.DAY
        os.utime(ad_blocker._cache_path, (mtime, mtime))
        return mtime

    def test_no_cache(self, ad_blocker, message_mock, caplog):
        """Without any lists yet, they are fetched without showing a message."""
        with caplog.at_level(logging.INFO):
            ad_blocker.auto_update()

        assert ad_blocker._cache_path.is_file()
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert not message_mock.messages
        assert_only_one_success_message(caplog.messages)

    def test_up_to_date(self, ad_blocker, monkeypatch):
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=3)

        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime == mtime

    def test_startup(self, ad_blocker):
        """When starting, we update lists which aren't outdated yet."""
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=0.5)

        ad_blocker.auto_update(startup=True)
        assert ad_blocker._cache_path.stat().st_mtime > mtime

    def test_startup_recently_updated(self, ad_blocker):
        """... unless we just did so, e.g. when restarting."""
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=0.02)

        ad_blocker.auto_update(startup=True)
        assert ad_blocker._cache_path.stat().st_mtime == mtime

    def test_startup_timer(self, ad_blocker, qtbot, monkeypatch):
        """Only the timer running once after starting updates that early."""
        monkeypatch.setattr(braveadblock, "_AUTO_UPDATE_STARTUP_DELAY", 0)
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=0.5)

        # What the other timer does
        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime == mtime

        ad_blocker.start_auto_update()
        startup_timer, _regular_timer = ad_blocker._auto_update_timers
        qtbot.wait_until(
            lambda: ad_blocker._cache_path.stat().st_mtime > mtime)
        assert not startup_timer.isActive()

    @pytest.mark.parametrize("reason", ["interval", "disabled", "basedir"])
    def test_startup_not_updating(self, ad_blocker, config_stub, reason):
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=0.5)
        if reason == "interval":
            config_stub.val.content.blocking.adblock.update_interval = 0
        elif reason == "disabled":
            config_stub.val.content.blocking.enabled = False
        elif reason == "basedir":
            ad_blocker._has_basedir = True

        ad_blocker.auto_update(startup=True)
        assert ad_blocker._cache_path.stat().st_mtime == mtime

    def test_outdated(self, ad_blocker):
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=5)

        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime > mtime

    def test_lists_changed(self, ad_blocker, config_stub, easylist_easyprivacy):
        """With other lists than the cache was built from, we update early."""
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=3)
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)

        config_stub.val.content.blocking.adblock.lists = [
            easylist_easyprivacy[1]]
        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime > mtime

        # ... but only once
        mtime = self._set_cache_age(ad_blocker, days=3)
        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime == mtime

    def test_lists_unknown(self, ad_blocker):
        """A cache from before we kept track of its lists is updated."""
        ad_blocker.adblock_update(quiet=True)
        ad_blocker._cache_lists_path.unlink()
        mtime = self._set_cache_age(ad_blocker, days=3)

        ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime > mtime
        assert ad_blocker._cache_lists_path.is_file()

    def test_lists_unreadable(self, ad_blocker, caplog):
        ad_blocker.adblock_update(quiet=True)
        ad_blocker._cache_lists_path.write_text("{", encoding="utf-8")
        mtime = self._set_cache_age(ad_blocker, days=3)

        with caplog.at_level(logging.ERROR):
            ad_blocker.auto_update()
        assert ad_blocker._cache_path.stat().st_mtime == mtime

    def test_lists_removed(self, ad_blocker, config_stub):
        ad_blocker.adblock_update(quiet=True)
        config_stub.val.content.blocking.adblock.lists = None
        ad_blocker.update_files()
        assert not ad_blocker._cache_path.exists()
        assert not ad_blocker._cache_lists_path.exists()

    @pytest.mark.parametrize("reason", [
        "interval", "disabled", "no-lists", "basedir", "running"])
    def test_not_updating(self, ad_blocker, config_stub, reason):
        if reason == "interval":
            config_stub.val.content.blocking.adblock.update_interval = 0
        elif reason == "disabled":
            config_stub.val.content.blocking.enabled = False
        elif reason == "no-lists":
            config_stub.val.content.blocking.adblock.lists = None
        elif reason == "basedir":
            ad_blocker._has_basedir = True
        elif reason == "running":
            ad_blocker._update_running = True

        ad_blocker.auto_update()
        assert not ad_blocker._cache_path.exists()

    def test_first_start_hint(self, ad_blocker, config_stub, message_mock):
        """The hint to update manually is only shown without auto-updates."""
        ad_blocker.read_cache()
        assert not message_mock.messages

        config_stub.val.content.blocking.adblock.update_interval = 0
        ad_blocker.read_cache()
        msg = message_mock.getmsg(usertypes.MessageLevel.info)
        assert msg.text == "Run :adblock-update to get adblock lists."

    @pytest.mark.parametrize("quiet", [True, False])
    def test_failure_keeps_filters(self, ad_blocker, config_stub, tmp_path,
                                   message_mock, caplog, quiet):
        """If no list can be read, the existing filters are kept."""
        ad_blocker.adblock_update(quiet=True)
        mtime = self._set_cache_age(ad_blocker, days=5)

        missing = QUrl.fromLocalFile(str(tmp_path / "missing.txt")).toString()
        config_stub.val.content.blocking.adblock.lists = [missing]

        # The inner one determines what caplog records.
        with caplog.at_level(logging.ERROR, 'message'), \
                caplog.at_level(logging.WARNING, 'network'):
            ad_blocker.adblock_update(quiet=quiet)

        assert ad_blocker._cache_path.stat().st_mtime == mtime
        assert_urls(ad_blocker, NOT_OKAY_URLS, True)
        assert not ad_blocker._update_running

        expected = ("braveadblock: None of the block lists could be read, "
                    "keeping the existing filters.")
        texts = [msg.text for msg in message_mock.messages
                 if msg.level == usertypes.MessageLevel.error]
        if quiet:
            assert expected in caplog.messages
            assert expected not in texts
        else:
            assert expected in texts

    def _is_blocked(self, ad_blocker, host):
        return ad_blocker._is_blocked(
            QUrl(f"https://{host}/x.js"), QUrl("https://example.com/"),
            ResourceType.script)

    @pytest.fixture
    def two_lists(self, config_stub, tmp_path):
        """Two lists, the paths of which are returned."""
        paths = []
        for name in ["first", "second"]:
            path = tmp_path / f"{name}.txt"
            path.write_text(f"||{name}.example^\n", encoding="utf-8")
            paths.append(path)
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString() for path in paths]
        return paths

    @pytest.mark.parametrize("quiet", [True, False])
    def test_failure_uses_previous_list(self, ad_blocker, two_lists,
                                        message_mock, caplog, quiet):
        """A list which can't be read is replaced by what we got before."""
        first, second = two_lists
        ad_blocker.adblock_update(quiet=True)
        assert not ad_blocker._cache_lists_changed()

        first.write_text("||updated.example^\n", encoding="utf-8")
        second.unlink()
        with caplog.at_level(logging.ERROR, 'message'), \
                caplog.at_level(logging.WARNING, 'network'):
            ad_blocker.adblock_update(quiet=quiet)

        assert self._is_blocked(ad_blocker, "updated.example")
        assert not self._is_blocked(ad_blocker, "first.example")
        assert self._is_blocked(ad_blocker, "second.example")

        expected = ("braveadblock: 1 block list(s) could not be read, using "
                    "what we got for them the last time (if anything).")
        texts = [msg.text for msg in message_mock.messages
                 if msg.level == usertypes.MessageLevel.error]
        if quiet:
            assert expected in caplog.messages
            assert expected not in texts
        else:
            assert expected in texts

        # We try again with the next automatic update, even with a new cache
        assert ad_blocker._cache_lists_changed()

        # Still the case when failing again
        with caplog.at_level(logging.ERROR):
            ad_blocker.adblock_update(quiet=True)
        assert self._is_blocked(ad_blocker, "second.example")
        assert ad_blocker._cache_lists_changed()

        second.write_text("||back.example^\n", encoding="utf-8")
        ad_blocker.auto_update()
        assert self._is_blocked(ad_blocker, "back.example")
        assert not self._is_blocked(ad_blocker, "second.example")
        assert not ad_blocker._cache_lists_changed()

    def test_failure_without_previous_list(self, ad_blocker, two_lists, caplog):
        """A list we never got doesn't keep us from using the other ones."""
        _first, second = two_lists
        second.unlink()
        with caplog.at_level(logging.ERROR):
            ad_blocker.adblock_update(quiet=True)

        assert self._is_blocked(ad_blocker, "first.example")
        assert not self._is_blocked(ad_blocker, "second.example")
        assert ad_blocker._cache_lists_changed()

    def test_list_copies_cleaned_up(self, ad_blocker, config_stub, two_lists):
        ad_blocker.adblock_update(quiet=True)
        assert len(list(ad_blocker._lists_dir.iterdir())) == 2

        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(two_lists[0])).toString()]
        ad_blocker.adblock_update(quiet=True)
        assert len(list(ad_blocker._lists_dir.iterdir())) == 1

        config_stub.val.content.blocking.adblock.lists = None
        ad_blocker.update_files()
        assert not ad_blocker._lists_dir.exists()

    def test_list_copy_unreadable(self, ad_blocker, two_lists, caplog):
        _first, second = two_lists
        ad_blocker.adblock_update(quiet=True)
        ad_blocker._list_copy_path(
            QUrl.fromLocalFile(str(second)).toString()).write_bytes(b"\xff")
        second.unlink()

        with caplog.at_level(logging.ERROR):
            ad_blocker.adblock_update(quiet=True)
        assert self._is_blocked(ad_blocker, "first.example")
        assert not self._is_blocked(ad_blocker, "second.example")


def _blocked_hosts(ad_blocker, hosts):
    return {
        host for host in hosts
        if ad_blocker._is_blocked(
            QUrl(f"https://{host}/x.js"), QUrl("https://example.com/"),
            ResourceType.script)
    }


def test_hosts_file(ad_blocker, config_stub, tmp_path):
    """A list can be in the format of a hosts file."""
    path = tmp_path / "hosts.txt"
    path.write_text(
        "# Some hosts\n"
        "127.0.0.1 localhost\n"
        "127.0.0.1 ads.example\n"
        "0.0.0.0 tracker.example www.tracker.example # both\n",
        encoding="utf-8")
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.adblock.lists = [
        QUrl.fromLocalFile(str(path)).toString()]
    ad_blocker.adblock_update()

    hosts = ["ads.example", "sub.ads.example", "tracker.example",
             "www.tracker.example", "localhost", "example.org"]
    assert _blocked_hosts(ad_blocker, hosts) == {
        "ads.example", "sub.ads.example", "tracker.example",
        "www.tracker.example"}


class TestIncludes:

    """Test lists which have other lists as a part of them."""

    HOSTS = ["main", "part", "nested", "firefox", "outside", "absolute"]

    @pytest.fixture
    def main_list(self, config_stub, tmp_path):
        directory = tmp_path / "lists"
        (directory / "parts").mkdir(parents=True)
        (tmp_path / "outside.txt").write_text(
            "||outside.example^\n", encoding="utf-8")
        (directory / "absolute.txt").write_text(
            "||absolute.example^\n", encoding="utf-8")
        (directory / "firefox.txt").write_text(
            "||firefox.example^\n", encoding="utf-8")
        (directory / "parts" / "nested.txt").write_text(
            "||nested.example^\n", encoding="utf-8")
        (directory / "parts" / "part.txt").write_text(
            "||part.example^\n"
            "!#include nested.txt\n"
            # Already part of the list
            "!#include part.txt\n",
            encoding="utf-8")

        path = directory / "main.txt"
        absolute = QUrl.fromLocalFile(str(directory / "absolute.txt"))
        path.write_text(
            "||main.example^\n"
            "!#include parts/part.txt\n"
            "!#if env_firefox\n"
            "!#include firefox.txt\n"
            "!#endif\n"
            # Like in uBlock Origin, only what's next to the list.
            "!#include ../outside.txt\n"
            f"!#include {absolute.toString()}\n"
            "!#include /absolute.txt\n",
            encoding="utf-8")
        config_stub.val.content.blocking.enabled = True
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString()]
        return path

    def _blocked(self, ad_blocker):
        return _blocked_hosts(
            ad_blocker, [f"{name}.example" for name in self.HOSTS])

    def test_included(self, ad_blocker, main_list, caplog):
        with caplog.at_level(logging.INFO):
            ad_blocker.adblock_update()
        assert_only_one_success_message(caplog.messages)
        assert self._blocked(ad_blocker) == {
            "main.example", "part.example", "nested.example"}
        # It's a single list to us
        assert len(list(ad_blocker._lists_dir.iterdir())) == 1
        assert not ad_blocker._cache_lists_changed()

    def test_include_missing(self, ad_blocker, config_stub, main_list, caplog):
        """A list we only got a part of is replaced by its last version."""
        other = main_list.parent / "other.txt"
        other.write_text("||other.example^\n", encoding="utf-8")
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString()
            for path in [main_list, other]]
        ad_blocker.adblock_update(quiet=True)
        nested = main_list.parent / "parts" / "nested.txt"
        nested.unlink()
        main_list.write_text(
            main_list.read_text(encoding="utf-8") + "||new.example^\n",
            encoding="utf-8")

        with caplog.at_level(logging.ERROR):
            ad_blocker.adblock_update(quiet=True)
        assert self._blocked(ad_blocker) == {
            "main.example", "part.example", "nested.example"}
        assert not _blocked_hosts(ad_blocker, ["new.example"])
        assert ad_blocker._cache_lists_changed()

    def test_include_limit(self, ad_blocker, main_list, monkeypatch):
        monkeypatch.setattr(braveadblock, "_MAX_INCLUDES", 1)
        ad_blocker.adblock_update(quiet=True)
        assert self._blocked(ad_blocker) == {"main.example", "part.example"}


class TestRegionalLists:

    """Test using the lists for the languages of the user."""

    GERMAN = "https://easylist.to/easylistgermany/easylistgermany.txt"

    @pytest.fixture(autouse=True)
    def settings(self, ad_blocker, config_stub, monkeypatch):
        config_stub.val.content.blocking.adblock.lists = [
            "https://example.com/list.txt"]
        config_stub.val.content.blocking.adblock.regional_lists = True
        config_stub.val.content.headers.accept_language = "en-US,en;q=0.9"
        monkeypatch.setattr(
            braveadblock.QLocale, "uiLanguages", lambda _self: ["en-US"])

    def _urls(self, ad_blocker):
        return [url.toString() for url in ad_blocker._list_urls()]

    def test_english_only(self, ad_blocker):
        assert self._urls(ad_blocker) == ["https://example.com/list.txt"]

    @pytest.mark.parametrize("accepted", [
        "de", "de-CH,de;q=0.9,en;q=0.8", "en, DE_ch ;q=0.5", "rm"])
    def test_accepted_language(self, ad_blocker, config_stub, accepted):
        config_stub.val.content.headers.accept_language = accepted
        assert self._urls(ad_blocker) == [
            "https://example.com/list.txt", self.GERMAN]

    def test_system_language(self, ad_blocker, config_stub, monkeypatch):
        config_stub.val.content.headers.accept_language = None
        monkeypatch.setattr(
            braveadblock.QLocale, "uiLanguages",
            lambda _self: ["de-CH", "de", "pl-PL"])
        urls = self._urls(ad_blocker)
        assert urls[0] == "https://example.com/list.txt"
        assert self.GERMAN in urls
        # A language with more than one list
        assert len([url for url in urls if "polish" in url or "cert.pl" in url]) == 2

    def test_no_duplicates(self, ad_blocker, config_stub):
        config_stub.val.content.headers.accept_language = "de,lb"
        config_stub.val.content.blocking.adblock.lists = [self.GERMAN]
        urls = self._urls(ad_blocker)
        assert urls.count(self.GERMAN) == 1

    def test_disabled(self, ad_blocker, config_stub):
        config_stub.val.content.headers.accept_language = "de"
        config_stub.val.content.blocking.adblock.regional_lists = False
        assert self._urls(ad_blocker) == ["https://example.com/list.txt"]

    def test_no_lists(self, ad_blocker, config_stub):
        """Without any lists, adblocking is off."""
        config_stub.val.content.headers.accept_language = "de"
        config_stub.val.content.blocking.adblock.lists = None
        assert not self._urls(ad_blocker)

    def test_language_changed(self, ad_blocker, config_stub):
        """Reading another language is a reason to get the lists again."""
        before = ad_blocker._configured_lists()
        config_stub.val.content.headers.accept_language = "de"
        after = ad_blocker._configured_lists()
        assert after["lists"] == [*before["lists"], self.GERMAN]

    def test_table(self):
        for codes, url in braveadblock._REGIONAL_LISTS:
            assert codes.split()
            assert QUrl(url).isValid()
            assert QUrl(url).scheme() == "https"


class TestResources:

    """Test handling the resources we get from uBlock Origin."""

    URL = QUrl("https://example.com/")

    @pytest.fixture(autouse=True)
    def rules(self, ad_blocker, config_stub, tmp_path):
        path = tmp_path / "rules.txt"
        path.write_text(
            "example.com##+js(set-constant, a, b)\n"
            "example.com##+js(new-scriptlet, c)\n",
            encoding="utf-8")
        config_stub.val.content.blocking.enabled = True
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString()]
        ad_blocker.adblock_update(quiet=True)

    def _new_resources(self):
        """What we have, plus a scriptlet uBlock Origin just got."""
        resources = json.loads(testutils.adblock_resources())
        resources.append({
            "name": "new-scriptlet.js",
            "aliases": [],
            "kind": {"mime": "application/javascript"},
            "content": "ZnVuY3Rpb24gbmV3U2NyaXB0bGV0KGEpIHt9",
            "dependencies": [],
        })
        return json.dumps(resources)

    @pytest.mark.parametrize("quiet", [True, False])
    def test_exported(self, ad_blocker, message_mock, caplog, quiet):
        version = ad_blocker.resources_version
        assert ad_blocker.scriptlet_calls(self.URL) == [
            ["setConstant", "a", "b"]]

        exported = self._new_resources()
        with caplog.at_level(logging.INFO):
            ad_blocker._on_resources_exported(exported, quiet=quiet)

        # Works right away, without getting the lists again
        assert sorted(ad_blocker.scriptlet_calls(self.URL)) == [
            ["newScriptlet", "c"], ["setConstant", "a", "b"]]
        assert ad_blocker.resources == exported
        assert ad_blocker.resources_version != version
        assert ad_blocker._resources_path.read_text(
            encoding="utf-8") == exported

        expected = "braveadblock: Scriptlets of uBlock Origin updated."
        if quiet:
            assert expected in caplog.messages
            assert not message_mock.messages
        else:
            assert message_mock.getmsg(
                usertypes.MessageLevel.info).text == expected

    @pytest.mark.parametrize("exported", [None, "", "[]", "{", '[{"x": 1}]'])
    @pytest.mark.parametrize("quiet", [True, False])
    def test_export_failed(self, ad_blocker, message_mock, caplog, exported,
                           quiet):
        """If we can't get them, we keep what we have."""
        version = ad_blocker.resources_version
        before = ad_blocker.resources

        with caplog.at_level(logging.ERROR, 'message'), \
                caplog.at_level(logging.WARNING, 'network'):
            ad_blocker._on_resources_exported(exported, quiet=quiet)

        assert ad_blocker.resources == before
        assert ad_blocker.resources_version == version
        assert ad_blocker._resources_path.read_text(
            encoding="utf-8") == before
        assert ad_blocker.scriptlet_calls(self.URL) == [
            ["setConstant", "a", "b"]]

        expected = ("braveadblock: Getting the scriptlets of uBlock Origin "
                    "failed, keeping the existing ones.")
        if quiet:
            assert expected in caplog.messages
            assert not message_mock.messages
        else:
            assert message_mock.getmsg(
                usertypes.MessageLevel.error).text == expected

    def test_kept_for_new_lists(self, ad_blocker):
        """New lists use the resources we have."""
        ad_blocker._on_resources_exported(self._new_resources(), quiet=True)
        ad_blocker.adblock_update(quiet=True)
        assert sorted(ad_blocker.scriptlet_calls(self.URL)) == [
            ["newScriptlet", "c"], ["setConstant", "a", "b"]]

    def test_none(self, config_stub, data_tmpdir):
        """Without resources, scriptlets and redirects have no effect."""
        blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(data_tmpdir / "other")))
        (data_tmpdir / "other").ensure(dir=True)
        blocker.read_cache()
        assert blocker.resources is None
        blocker.adblock_update(quiet=True)
        assert blocker.scriptlets(self.URL) is None
        assert blocker.scriptlet_calls(self.URL) == []

    @pytest.mark.parametrize("content", [b"{", b"[]", b"\xff"])
    def test_unreadable(self, ad_blocker, data_tmpdir, caplog, content):
        ad_blocker._resources_path.write_bytes(content)
        blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(data_tmpdir)))
        with caplog.at_level(logging.ERROR):
            blocker.read_cache()
        assert blocker.resources is None
        assert any(msg.startswith("Reading adblock resources failed")
                   for msg in caplog.messages)

    def test_missing_resources_are_fetched(self, config_stub, data_tmpdir,
                                           easylist_easyprivacy):
        """Without resources, the next automatic update is due."""
        config_stub.val.content.blocking.adblock.lists = easylist_easyprivacy
        config_stub.val.content.blocking.adblock.update_interval = 1
        directory = data_tmpdir / "fresh"
        directory.ensure(dir=True)
        blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(directory)))
        blocker.adblock_update(quiet=True)
        assert not blocker._lists_outdated()

        config_stub.val.content.blocking.adblock.ublock_url = (
            "https://example.com/ublock/")
        assert blocker._lists_outdated()

        blocker._on_resources_exported(
            testutils.adblock_resources(), quiet=True)
        assert not blocker._lists_outdated()

    def test_no_export_without_url(self, ad_blocker):
        ad_blocker._update_resources(quiet=True)
        assert ad_blocker._resource_export is None


def test_denyallow(ad_blocker, config_stub, tmp_path):
    """A site can be kept from loading things from anywhere but some hosts."""
    path = tmp_path / "rules.txt"
    path.write_text(
        "*$script,3p,denyallow=cdn.example|captcha.example,domain=site.example\n",
        encoding="utf-8")
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.adblock.lists = [
        QUrl.fromLocalFile(str(path)).toString()]
    ad_blocker.adblock_update()

    def is_blocked(url, first_party, resource_type=ResourceType.script):
        return ad_blocker._is_blocked(
            QUrl(url), QUrl(first_party), resource_type)

    site = "https://site.example/page"
    assert is_blocked("https://evil.example/x.js", site)
    assert not is_blocked("https://cdn.example/lib.js", site)
    assert not is_blocked("https://www.captcha.example/api.js", site)
    # Neither from elsewhere, nor a script, nor on that site
    assert not is_blocked("https://site.example/own.js", site)
    assert not is_blocked(
        "https://evil.example/x.png", site, ResourceType.image)
    assert not is_blocked("https://evil.example/x.js", "https://other.example/")


def test_if_directives(ad_blocker, config_stub, tmp_path):
    """Rules for other browsers than ours are left out."""
    path = tmp_path / "rules.txt"
    path.write_text("\n".join([
        "!#if env_firefox",
        "||firefox.example.org^",
        "!#else",
        "||chromium.example.org^",
        "!#endif",
        "!#if !cap_html_filtering",
        "||nohtml.example.org^",
        "!#endif",
    ]), encoding="utf-8")
    config_stub.val.content.blocking.enabled = True
    config_stub.val.content.blocking.adblock.lists = [
        QUrl.fromLocalFile(str(path)).toString()]
    ad_blocker.adblock_update()

    first_party = QUrl("https://example.com/")
    blocked = {
        host: ad_blocker._is_blocked(
            QUrl(f"https://{host}.example.org/x.js"), first_party,
            ResourceType.script)
        for host in ["firefox", "chromium", "nohtml"]
    }
    assert blocked == {"firefox": False, "chromium": True, "nohtml": True}


class TestCosmetic:

    """Test getting the rules to hide elements of a page."""

    RULES = """
        example.com##.site-ad
        example.org##.other-site-ad
        ##.generic-ad
        ###generic-id
        ##.excepted-ad
        example.com#@#.excepted-ad
        ##div[data-ad]
        example.com##.restyled:style(color: red !important)
        example.com##.card:has(.sponsored)
        example.com##.post:has-text(/Promoted|Sponsored/):upward(2)
        example.com##.overlay:remove()
        regex.example##.post:has-text(/^\\s*Ad\\d+\\.$/)
        nogeneric.example#@#+generichide
        @@||nogeneric.example^$generichide
        example.com##+js(set-constant, adsBlocked, false)
        example.com##+js(no-setTimeout-if, /nag\\d+/)
        example.com##+js(trusted-set-cookie, consent, yes)
        example.com##+js(does-not-exist, foo)
        example.org##+js(abort-on-property-read, BlockAdBlock)
        example.org#@#+js(abort-on-property-read, BlockAdBlock)
    """

    @pytest.fixture(autouse=True)
    def rules(self, ad_blocker, config_stub, tmp_path):
        path = tmp_path / "cosmetic.txt"
        path.write_text(textwrap.dedent(self.RULES), encoding="utf-8")
        config_stub.val.content.blocking.adblock.lists = [
            QUrl.fromLocalFile(str(path)).toString()]
        config_stub.val.content.blocking.enabled = True
        config_stub.val.content.blocking.adblock.hide_elements = True
        ad_blocker.adblock_update(quiet=True)

    def test_resources(self, ad_blocker):
        res = ad_blocker.cosmetic_resources(QUrl("https://example.com/page"))
        assert res is not None
        # Generic rules for a single class/ID are not part of this
        assert res.hide_selectors == [
            ".card:has(.sponsored)", ".site-ad", "div[data-ad]"]
        assert res.procedural == [
            {
                "selector": [{"type": "css-selector", "arg": ".overlay"}],
                "action": {"type": "remove"},
            },
            {
                "selector": [
                    {"type": "css-selector", "arg": ".post"},
                    {"type": "has-text", "arg": "/Promoted|Sponsored/"},
                    {"type": "upward", "arg": "2"},
                ],
            },
            {
                "selector": [{"type": "css-selector", "arg": ".restyled"}],
                "action": {"type": "style", "arg": "color: red !important"},
            },
        ]
        assert res.exceptions == {".excepted-ad"}
        assert res.generic

    def test_resources_other_site(self, ad_blocker):
        res = ad_blocker.cosmetic_resources(QUrl("https://example.net/"))
        assert res is not None
        assert res.hide_selectors == ["div[data-ad]"]
        assert not res.procedural
        assert not res.exceptions

    def test_procedural_regex(self, ad_blocker):
        """Regexes get to us the way they are written in the list."""
        res = ad_blocker.cosmetic_resources(QUrl("https://regex.example/"))
        assert res is not None
        assert res.procedural == [{
            "selector": [
                {"type": "css-selector", "arg": ".post"},
                {"type": "has-text", "arg": r"/^\s*Ad\d+\.$/"},
            ],
        }]

    def test_generichide(self, ad_blocker):
        res = ad_blocker.cosmetic_resources(QUrl("https://nogeneric.example/"))
        assert res is not None
        assert not res.generic

    @pytest.mark.parametrize("url", [
        "qute://version", "file:///tmp/foo.html", "about:blank", ""])
    def test_resources_unsupported_url(self, ad_blocker, url):
        assert ad_blocker.cosmetic_resources(QUrl(url)) is None

    @pytest.mark.parametrize("setting", [
        "content.blocking.enabled", "content.blocking.adblock.hide_elements"])
    def test_resources_disabled(self, ad_blocker, config_stub, setting):
        url = QUrl("https://example.com/page")
        config_stub.set_obj(setting, False)
        assert ad_blocker.cosmetic_resources(url) is None

    def test_resources_disabled_for_url(self, ad_blocker, config_stub):
        config_stub.set_str("content.blocking.adblock.hide_elements", "false",
                            pattern=urlmatch.UrlPattern("*://example.com/*"))
        assert ad_blocker.cosmetic_resources(QUrl("https://example.com/")) is None
        assert ad_blocker.cosmetic_resources(QUrl("https://example.net/")) is not None

    def test_generic_hide_selectors(self, ad_blocker):
        selectors = ad_blocker.generic_hide_selectors(
            classes=["generic-ad", "excepted-ad", "unknown"],
            ids=["generic-id", "unknown"],
            exceptions=set(),
        )
        assert sorted(selectors) == ["#generic-id", ".excepted-ad", ".generic-ad"]

    def test_generic_hide_selectors_exceptions(self, ad_blocker):
        selectors = ad_blocker.generic_hide_selectors(
            classes=["generic-ad", "excepted-ad"],
            ids=[],
            exceptions={".excepted-ad"},
        )
        assert selectors == [".generic-ad"]

    def test_scriptlets(self, ad_blocker):
        code = ad_blocker.scriptlets(QUrl("https://example.com/page"))
        assert code is not None
        # The functions of uBlock Origin, and their dependencies
        assert "function setConstant(" in code
        assert "function safeSelf(" in code
        # Called with the arguments of the rules, unharmed
        assert 'setConstant("adsBlocked", "false")' in code
        assert r'preventSetTimeout("/nag\\d+/")' in code

    def test_scriptlets_untrusted(self, ad_blocker):
        """Scriptlets needing a trusted list are not available by default."""
        code = ad_blocker.scriptlets(QUrl("https://example.com/page"))
        assert "trustedSetCookie(" not in code
        assert '"consent"' not in code

    def test_scriptlets_trusted(self, ad_blocker, config_stub):
        lists = [
            url.toString()
            for url in config_stub.val.content.blocking.adblock.lists]
        config_stub.val.content.blocking.adblock.trusted_lists = [
            "https://example.org/other-list.txt", *lists]
        ad_blocker.adblock_update(quiet=True)

        code = ad_blocker.scriptlets(QUrl("https://example.com/page"))
        assert 'trustedSetCookie("consent", "yes")' in code

    def test_trusted_lists_changed(self, ad_blocker, config_stub):
        """Trusting a list is a reason to get the lists again."""
        assert not ad_blocker._cache_lists_changed()

        # Not one of our lists, so nothing changed
        config_stub.val.content.blocking.adblock.trusted_lists = [
            "https://example.org/other-list.txt"]
        assert not ad_blocker._cache_lists_changed()

        config_stub.val.content.blocking.adblock.trusted_lists = [
            url.toString()
            for url in config_stub.val.content.blocking.adblock.lists]
        assert ad_blocker._cache_lists_changed()

    def test_scriptlet_calls(self, ad_blocker):
        calls = ad_blocker.scriptlet_calls(QUrl("https://example.com/page"))
        assert sorted(calls) == [
            ["preventSetTimeout", r"/nag\d+/"],
            ["setConstant", "adsBlocked", "false"],
        ]

    @pytest.mark.parametrize("url", [
        "https://example.net/", "https://example.org/", "null", ""])
    def test_no_scriptlet_calls(self, ad_blocker, url):
        assert ad_blocker.scriptlet_calls(QUrl(url)) == []

    def test_scriptlet_calls_unexpected(self, ad_blocker, monkeypatch):
        """If the engine changes what it gives us, we run nothing."""
        monkeypatch.setattr(
            ad_blocker, "scriptlets", lambda _url: "function f() {}\nf(1);\n")
        assert ad_blocker.scriptlet_calls(QUrl("https://example.com/")) == []

    @pytest.mark.parametrize("url", [
        "https://example.net/",  # no rules
        "https://example.org/",  # excepted
        "qute://version", "file:///tmp/foo.html", "about:blank", ""])
    def test_no_scriptlets(self, ad_blocker, url):
        assert ad_blocker.scriptlets(QUrl(url)) is None

    @pytest.mark.parametrize("setting", [
        "content.blocking.enabled", "content.blocking.adblock.scriptlets"])
    def test_scriptlets_disabled(self, ad_blocker, config_stub, setting):
        config_stub.set_obj(setting, False)
        assert ad_blocker.scriptlets(QUrl("https://example.com/")) is None

    def test_scriptlets_independent(self, ad_blocker, config_stub):
        """Hiding elements and scriptlets can be turned off separately."""
        url = QUrl("https://example.com/")
        config_stub.val.content.blocking.adblock.hide_elements = False
        assert ad_blocker.cosmetic_resources(url) is None
        assert ad_blocker.scriptlets(url) is not None

        config_stub.val.content.blocking.adblock.hide_elements = True
        config_stub.val.content.blocking.adblock.scriptlets = False
        assert ad_blocker.cosmetic_resources(url) is not None
        assert ad_blocker.scriptlets(url) is None

    def test_from_cache(self, ad_blocker, data_tmpdir):
        """The rules are still there after restarting."""
        new_blocker = braveadblock.BraveAdBlocker(
            data_dir=pathlib.Path(str(data_tmpdir)))
        new_blocker.read_cache()
        res = new_blocker.cosmetic_resources(QUrl("https://example.com/page"))
        assert res is not None
        assert ".site-ad" in res.hide_selectors
        assert new_blocker.generic_hide_selectors(
            classes=["generic-ad"], ids=[], exceptions=set()) == [".generic-ad"]
        assert new_blocker.scriptlets(QUrl("https://example.com/")) is not None


def test_resource_type_strings_complete():
    defined = set(braveadblock._RESOURCE_TYPE_STRINGS) - {None}
    assert defined == set(ResourceType)
