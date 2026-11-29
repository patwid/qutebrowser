# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Brave's adblock engine, and the resources of uBlock Origin for it."""

import importlib.resources

from qute_adblock._native import (  # pylint: disable=no-name-in-module
    __version__,
    BlockerResult,
    DeserializationError,
    Engine,
    FilterSet,
    UrlSpecificResources,
    includes,
)

__all__ = [
    "__version__",
    "BlockerResult",
    "DeserializationError",
    "Engine",
    "FilterSet",
    "UrlSpecificResources",
    "includes",
    "scriptlets",
]


def scriptlets() -> str | None:
    """Get the scriptlets of uBlock Origin, to pass to Engine.use_resources().

    This includes its redirect resources, i.e. what `$redirect` rules replace
    requests with.

    Return:
        None if the package was built without them (see scriptlets.mjs).
    """
    path = importlib.resources.files(__name__) / "scriptlets.json"
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
