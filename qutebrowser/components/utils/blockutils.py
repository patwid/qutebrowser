# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Code that is shared between the host blocker and Brave ad blocker."""

import os
import logging
import functools
from typing import IO

from qutebrowser.qt.core import QUrl, QObject, pyqtSignal

from qutebrowser.api import downloads, message, config

logger = logging.getLogger("network")


class FakeDownload(downloads.TempDownload):

    """A download stub to use on_download_finished with local files."""

    def __init__(self, fileobj: IO[bytes]) -> None:
        # pylint: disable=super-init-not-called
        self.fileobj = fileobj
        self.successful = True


class BlocklistDownloads(QObject):
    """Download blocklists from the given URLs.

    Attributes:
        single_download_finished:
            A signal that is emitted when a single download has finished. The
            listening slot is provided with the download object.
        list_downloaded:
            The same, but with the URL the download is for as well. For a
            file in a local directory, this is the URL of the directory.
        all_downloads_finished:
            A signal that is emitted when all downloads have finished. The
            first argument is the number of items downloaded.
        _urls: The URLs to download.
        _quiet: Whether failing downloads are only logged.
        _in_progress: The DownloadItems which are currently downloading.
        _done_count: How many files have been read successfully.
        failed_count: How many URLs or files could not be read.
        _finished_registering_downloads:
            Used to make sure that if all the downloads finish really quickly,
            before all of the block-lists have been added to the download
            queue, we don't emit `single_download_finished`.
        _started: Has the `initiate` method been called?
        _finished: Has `all_downloads_finished` been emitted?
    """

    single_download_finished = pyqtSignal(object)  # arg: the file object
    list_downloaded = pyqtSignal(QUrl, object)  # args: URL, the file object
    all_downloads_finished = pyqtSignal(int)  # arg: download count

    def __init__(self, urls: list[QUrl], parent: QObject | None = None, *,
                 quiet: bool = False) -> None:
        super().__init__(parent)
        self._urls = urls
        self._quiet = quiet

        self._in_progress: list[downloads.TempDownload] = []
        self._done_count = 0
        self.failed_count = 0
        self._finished_registering_downloads = False
        self._started = False
        self._finished = False

    def initiate(self) -> None:
        """Initiate downloads of each url in `self._urls`."""
        if self._started:
            raise ValueError("This download has already been initiated")
        self._started = True

        if not self._urls:
            self._finished = True
            self.all_downloads_finished.emit(self._done_count)
            return

        for url in self._urls:
            self._download_blocklist_url(url)
        self._finished_registering_downloads = True

        if not self._in_progress and not self._finished:
            # The in-progress list is empty but we still haven't called the
            # completion callback yet. This happens when all downloads finish
            # before we've set `_finished_registering_downloads` to False.
            self._finished = True
            self.all_downloads_finished.emit(self._done_count)

    def add_url(self, url: QUrl) -> None:
        """Download one more URL, which turned out to be needed.

        This can be called when handling a download which finished, i.e.
        before all of them are finished.
        """
        if not self._started or self._finished:
            raise ValueError("Downloads are not running")
        self._download_blocklist_url(url)

    def _download_blocklist_url(self, url: QUrl) -> None:
        """Take a blocklist url and queue it for download.

        Args:
            url: url to download
        """
        if url.scheme() == "file":
            # The URL describes a local file on disk if the url scheme is
            # "file://". We handle those as a special case.
            filename = url.toLocalFile()
            if os.path.isdir(filename):
                for entry in os.scandir(filename):
                    if entry.is_file():
                        self._import_local(entry.path, url)
            else:
                self._import_local(filename, url)
        else:
            download = downloads.download_temp(url, quiet=self._quiet)
            self._in_progress.append(download)
            download.finished.connect(
                functools.partial(self._on_download_finished, download, url)
            )

    def _import_local(self, filename: str, url: QUrl) -> None:
        """Pretend that a local file was downloaded from the internet.

        Args:
            filename: path to a local file to import.
            url: The URL from the list of URLs this file is for.
        """
        try:
            fileobj = open(filename, "rb")  # pylint: disable=consider-using-with
        except OSError as e:
            text = "blockutils: Error while reading {}: {}".format(
                filename, e.strerror)
            if self._quiet:
                logger.warning(text)
            else:
                message.error(text)
            self.failed_count += 1
            return
        download = FakeDownload(fileobj)
        self._in_progress.append(download)
        self._on_download_finished(download, url)

    def _on_download_finished(
        self, download: downloads.TempDownload, url: QUrl
    ) -> None:
        """Check if all downloads are finished and if so, trigger callback.

        Arguments:
            download: The finished download.
            url: The URL it is for.
        """
        self._in_progress.remove(download)
        if download.successful:
            self._done_count += 1
            try:
                # Call the user-provided callback
                self.single_download_finished.emit(download.fileobj)
                if not download.fileobj.closed:
                    # ... by what handled the signal above
                    self.list_downloaded.emit(url, download.fileobj)
            finally:
                download.fileobj.close()
        else:
            self.failed_count += 1
        if (
            not self._in_progress
            and self._finished_registering_downloads
            # ... by a local file added via add_url() above
            and not self._finished
        ):
            self._finished = True
            self.all_downloads_finished.emit(self._done_count)


def is_whitelisted_url(url: QUrl) -> bool:
    """Check if the given URL is on the adblock whitelist."""
    whitelist = config.val.content.blocking.whitelist
    return any(pattern.matches(url) for pattern in whitelist)
