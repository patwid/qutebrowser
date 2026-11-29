# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Brave's adblock engine."""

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
]
