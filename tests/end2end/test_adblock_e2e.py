# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""End to end tests for adblocking."""

import time
import logging

import pytest

try:
    import qute_adblock
except ImportError:
    qute_adblock = None

needs_adblock_lib = pytest.mark.skipif(
    qute_adblock is None, reason="Needs 'qute_adblock' library")


def _update_lists(quteproc, server, name, *, trusted=False):
    """Use the given list, and our stand-in for uBlock Origin's sources."""
    data = f'http://localhost:{server.port}/data/blocking'
    quteproc.set_setting('content.blocking.adblock.regional_lists', 'false')
    quteproc.set_setting('content.blocking.adblock.ublock_url',
                         f'{data}/ublock/')
    if trusted:
        quteproc.set_setting('content.blocking.adblock.trusted_lists',
                             f"['{data}/{name}']")
    quteproc.set_setting('content.blocking.adblock.lists',
                         f"['{data}/{name}']")
    quteproc.send_cmd(':adblock-update')
    quteproc.wait_for(
        message="braveadblock: Filters successfully read from 1 sources.")
    quteproc.wait_for(
        message="braveadblock: Scriptlets of uBlock Origin updated.")


@needs_adblock_lib
def test_adblock(quteproc, server):
    _update_lists(quteproc, server, 'qutebrowser-adblock')

    quteproc.open_path('data/blocking/external_logo.html')
    quteproc.wait_for(
        message="Request to https://qutebrowser.org/icons/qutebrowser.svg blocked "
                "by ad blocker.")


@needs_adblock_lib
def test_resources_unavailable(quteproc, server):
    """Without the sources of uBlock Origin, we keep what we have."""
    _update_lists(quteproc, server, 'cosmetic-rules.txt')

    quteproc.set_setting(
        'content.blocking.adblock.ublock_url', 'file:///does-not-exist/')
    quteproc.send_cmd(':adblock-update')
    quteproc.mark_expected(
        loglevel=logging.ERROR,
        message="braveadblock: Getting the scriptlets of uBlock Origin "
                "failed, keeping the existing ones.")

    quteproc.open_path('data/blocking/scriptlets.html')
    quteproc.wait_for_js('scriptlet results shown')
    assert 'constant: false' in quteproc.get_content()


def _wait_for_content(quteproc, check):
    """Wait until the text of the page fulfills the given check."""
    content = None
    for _ in range(50):
        content = quteproc.get_content()
        if check(content):
            return content
        time.sleep(0.1)
    raise AssertionError(f"Unexpected page content: {content}")


@pytest.fixture
def cosmetic_rules(quteproc, server):
    _update_lists(quteproc, server, 'cosmetic-rules.txt')


@needs_adblock_lib
def test_cosmetic_filtering(quteproc, cosmetic_rules):
    quteproc.open_path('data/blocking/cosmetic.html')
    content = _wait_for_content(quteproc, lambda text: 'hidden:' not in text)

    assert 'kept: regular content' in content
    assert 'kept: rule for another site' in content
    assert 'kept: generic rule with exception' in content

    # Elements added later are hidden too
    quteproc.send_cmd(':jseval --quiet --world main add_late_ad()')
    quteproc.wait_for_js('late ad added')
    _wait_for_content(quteproc, lambda text: 'hidden:' not in text)

    # Rules changing the style are applied
    quteproc.send_cmd(
        ':jseval --world main '
        'getComputedStyle(document.querySelector(".restyled")).visibility')
    quteproc.wait_for(message='hidden', category='message')


@needs_adblock_lib
def test_cosmetic_filtering_stylesheet_dropped(quteproc, cosmetic_rules):
    """A page getting rid of our stylesheet only helps it for a moment."""
    quteproc.open_path('data/blocking/cosmetic.html')
    _wait_for_content(quteproc, lambda text: 'hidden:' not in text)

    quteproc.send_cmd(
        ':jseval --quiet --world main document.adoptedStyleSheets = []')
    _wait_for_content(quteproc, lambda text: 'hidden:' in text)
    _wait_for_content(quteproc, lambda text: 'hidden:' not in text)


@needs_adblock_lib
def test_procedural_filtering(quteproc, cosmetic_rules):
    """Rules which need more than CSS are applied too."""
    quteproc.open_path('data/blocking/cosmetic.html')
    content = _wait_for_content(quteproc, lambda text: 'hidden:' not in text)

    for kept in [
        'kept: :has() rule without a match',
        'kept: regular post',
        'kept: matches-css rule without a match',
        'kept: next to xpath rule',
        'kept: matches-path rule for another page',
        'kept: class and attribute removed',
    ]:
        assert kept in content

    quteproc.send_cmd(':jseval --quiet --world main add_late_post()')
    quteproc.wait_for_js('late post added')
    _wait_for_content(quteproc, lambda text: 'hidden:' not in text)

    for code, expected in [
        # Removed, not only hidden
        ('String(document.querySelector(".overlay"))', 'null'),
        ('document.querySelector(".locked").className', 'locked clickable'),
        ('String(document.querySelector(".locked").hasAttribute("onclick"))',
         'false'),
        ('getComputedStyle(document.querySelector(".procedural-restyled"))'
         '.visibility', 'hidden'),
    ]:
        quteproc.send_cmd(f':jseval --world main {code}')
        quteproc.wait_for(message=expected, category='message')


@needs_adblock_lib
def test_scriptlets(quteproc, cosmetic_rules):
    quteproc.open_path('data/blocking/scriptlets.html')
    quteproc.wait_for_js('scriptlet results shown')
    content = quteproc.get_content()

    assert 'constant: false' in content
    assert 'property read: aborted' in content
    assert 'nag timer: no' in content
    # Needs a trusted list, which we don't have
    assert 'trusted: original' in content


@needs_adblock_lib
@pytest.mark.parametrize('setting', [
    'content.blocking.adblock.scriptlets',
    'content.blocking.enabled',
])
def test_scriptlets_disabled(quteproc, cosmetic_rules, setting):
    quteproc.set_setting(setting, 'false')
    quteproc.open_path('data/blocking/scriptlets.html')
    quteproc.wait_for_js('scriptlet results shown')
    content = quteproc.get_content()

    assert 'constant: true' in content
    assert 'property read: allowed' in content
    assert 'nag timer: yes' in content


@needs_adblock_lib
def test_scriptlets_other_page(quteproc, cosmetic_rules):
    """Scriptlets of a page don't leak into the next one."""
    quteproc.open_path('data/blocking/scriptlets.html')
    quteproc.wait_for_js('scriptlet results shown')

    quteproc.set_setting('content.blocking.adblock.scriptlets', 'false')
    quteproc.open_path('data/blocking/scriptlets.html?again')
    quteproc.wait_for_js('scriptlet results shown')
    assert 'constant: true' in quteproc.get_content()


@pytest.fixture
def trusted_rules(quteproc, server):
    _update_lists(quteproc, server, 'cosmetic-rules.txt', trusted=True)


@needs_adblock_lib
def test_scriptlets_trusted(quteproc, trusted_rules):
    """A list we trust can use every scriptlet."""
    quteproc.open_path('data/blocking/scriptlets.html')
    quteproc.wait_for_js('scriptlet results shown')
    content = quteproc.get_content()

    assert 'constant: false' in content
    assert 'trusted: changed' in content


@needs_adblock_lib
def test_frames(quteproc, cosmetic_rules):
    """Frames get the rules for their site."""
    quteproc.open_path('data/blocking/frames.html')
    quteproc.wait_for_js('frame results shown')
    content = quteproc.get_content()

    assert 'frame constant: false' in content
    assert 'inline frame constant: false' in content
    assert 'hidden:' not in content
    assert 'frame kept: rule for the site of the page' in content
    assert 'frame kept: regular frame content' in content


@needs_adblock_lib
@pytest.mark.parametrize('setting, constant, hidden', [
    ('content.blocking.adblock.scriptlets', True, True),
    ('content.blocking.adblock.hide_elements', False, False),
    ('content.blocking.enabled', True, False),
])
def test_frames_disabled(quteproc, cosmetic_rules, setting, constant, hidden):
    """What's turned off for a page is turned off for its frames."""
    quteproc.set_setting(setting, 'false')
    quteproc.open_path('data/blocking/frames.html')
    quteproc.wait_for_js('frame results shown')
    content = quteproc.get_content()

    assert f'frame constant: {str(constant).lower()}' in content
    assert f'inline frame constant: {str(constant).lower()}' in content
    assert ('frame hidden: generic rule in frame' in content) != hidden


@needs_adblock_lib
def test_csp(quteproc, cosmetic_rules):
    """$csp rules add to the policy of a page, before its first script."""
    quteproc.open_path('data/blocking/csp.html')
    assert 'inline script: blocked' in quteproc.get_content()

    quteproc.send_cmd(
        ':jseval --world main String(window.quteInlineScriptRan)')
    quteproc.wait_for(message='undefined', category='message')


@needs_adblock_lib
def test_csp_disabled(quteproc, cosmetic_rules):
    quteproc.set_setting('content.blocking.enabled', 'false')
    quteproc.open_path('data/blocking/csp.html')
    assert 'inline script: ran' in quteproc.get_content()


@needs_adblock_lib
def test_csp_frame(quteproc, cosmetic_rules):
    quteproc.open_path('data/blocking/csp-frame.html')
    quteproc.wait_for_js('csp frame result shown')
    assert 'frame inline script: blocked' in quteproc.get_content()


@needs_adblock_lib
def test_csp_frame_disabled(quteproc, cosmetic_rules):
    quteproc.set_setting('content.blocking.enabled', 'false')
    quteproc.open_path('data/blocking/csp-frame.html')
    quteproc.wait_for_js('csp frame result shown')
    assert 'frame inline script: ran' in quteproc.get_content()


def _tab_count(quteproc):
    return len(quteproc.get_session()['windows'][0]['tabs'])


@pytest.fixture
def popup_page(quteproc, cosmetic_rules):
    quteproc.open_path('data/blocking/popup.html')
    quteproc.send_cmd(':tab-only')
    assert _tab_count(quteproc) == 1


@needs_adblock_lib
@pytest.mark.parametrize('elem', ['ad', 'script'])
def test_popup(quteproc, popup_page, elem):
    """$popup rules close what a page opens in a new tab."""
    quteproc.send_cmd(f':click-element id {elem}')
    quteproc.wait_for(message='Popup blocked: *', category='message')
    assert _tab_count(quteproc) == 1


@needs_adblock_lib
def test_popup_other_url(quteproc, popup_page):
    quteproc.send_cmd(':click-element id content')
    quteproc.wait_for_load_finished('data/hello.txt')
    assert _tab_count(quteproc) == 2


@needs_adblock_lib
def test_popup_same_tab(quteproc, popup_page):
    """Those rules aren't about what a page opens in its own tab."""
    quteproc.send_cmd(':click-element id same-tab')
    quteproc.wait_for_load_finished('data/blocking/popup-ad.html')
    assert _tab_count(quteproc) == 1


@needs_adblock_lib
def test_popup_disabled(quteproc, popup_page):
    quteproc.set_setting('content.blocking.enabled', 'false')
    quteproc.send_cmd(':click-element id ad')
    quteproc.wait_for_load_finished('data/blocking/popup-ad.html')
    assert _tab_count(quteproc) == 2


@needs_adblock_lib
def test_redirect(quteproc, cosmetic_rules):
    """$redirect rules replace requests, unnoticed by the page."""
    quteproc.open_path('data/blocking/redirect.html')
    quteproc.wait_for_js('redirect results shown')
    content = quteproc.get_content()

    assert 'redirected: loaded' in content
    assert 'real script: false' in content
    assert 'api: object' in content
    assert 'data: {}' in content
    assert 'reuse: 403' in content
    assert 'blocked: failed' in content


@needs_adblock_lib
def test_redirect_disabled(quteproc, cosmetic_rules):
    quteproc.set_setting('content.blocking.enabled', 'false')
    quteproc.open_path('data/blocking/redirect.html')
    quteproc.wait_for_js('redirect results shown')
    content = quteproc.get_content()

    assert 'real script: true' in content
    assert 'data: {"real": true}' in content
    assert 'blocked: loaded' in content


@needs_adblock_lib
def test_removeparam(quteproc, cosmetic_rules, server):
    quteproc.open_path('data/hello.txt?qute_tracking=abc&page=2', wait=False)
    quteproc.wait_for_load_finished('data/hello.txt?page=2')
    assert server.get_requests()[-1].path == '/data/hello.txt?page=2'


@needs_adblock_lib
@pytest.mark.parametrize('setting', [
    'content.blocking.adblock.hide_elements',
    'content.blocking.enabled',
])
def test_cosmetic_filtering_disabled(quteproc, cosmetic_rules, setting):
    quteproc.set_setting(setting, 'false')
    quteproc.open_path('data/blocking/cosmetic.html')
    quteproc.wait_for(message='Cosmetic rules disabled for *')
    content = quteproc.get_content()
    assert 'hidden: site-specific rule' in content
    assert 'hidden: generic class rule' in content
