from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from loguru import logger

from flexget import plugin
from flexget.components.sftp.base import (
    DEFAULT_CONNECT_TRIES,
    DEFAULT_SFTP_PORT,
    DEFAULT_SOCKET_TIMEOUT_SEC,
    SFTPConfig,
    sftp_session,
)
from flexget.event import event
from flexget.task import TaskAbort
from flexget.utils.template import RenderError, render_from_entry

if TYPE_CHECKING:
    from asyncssh import SFTPClient

    from flexget.entry import Entry
    from flexget.task import Task

with contextlib.suppress(ImportError):
    import asyncssh

logger = logger.bind(name='sftp_download')

MAX_CONCURRENT_CONNECTIONS = 3
MAX_CONCURRENT_ENTRIES = 3


class SftpDownload:
    """Download files from a SFTP server.

    This plugin requires the asyncssh Python module and its dependencies.

    Configuration options

    ==================   =============================================================================
    Option               Description
    ==================   =============================================================================
    to                   Destination path; supports Jinja2 templating on the input entry. Fields such
                         as series_name must be populated prior to input into this plugin using
                         metainfo_series or similar.
    recursive            Indicates whether to download directory contents recursively.
    delete_origin        Indicates whether to delete the remote files(s) once they've been downloaded.
    socket_timeout_sec   Socket timeout in seconds
    connection_tries     Number of times to attempt to connect before failing (default 3).
    ==================   =============================================================================

    Example::

      sftp_download:
          to: '/Volumes/External/Drobo/downloads'
          delete_origin: False
    """

    schema = {
        'type': 'object',
        'properties': {
            'to': {'type': 'string', 'format': 'path'},
            'recursive': {'type': 'boolean', 'default': True},
            'delete_origin': {'type': 'boolean', 'default': False},
            'socket_timeout_sec': {'type': 'integer', 'default': DEFAULT_SOCKET_TIMEOUT_SEC},
            'connection_tries': {'type': 'integer', 'default': DEFAULT_CONNECT_TRIES},
        },
        'required': ['to'],
        'additionalProperties': False,
    }

    @classmethod
    def on_task_output(cls, task: Task, config: dict) -> None:
        """Register this as an output plugin."""

    @classmethod
    def on_task_download(cls, task: Task, config: dict) -> None:
        """Task handler for sftp_download plugin."""
        # Group the entries by connection, so we can reuse it
        groups: dict[SFTPConfig, list[Entry]] = defaultdict(list)
        for entry in task.accepted:
            if sftp_config := cls._get_sftp_config(entry):
                groups[sftp_config].append(entry)
        if groups:
            asyncio.run(cls._download_groups(groups, config))

    @staticmethod
    def _get_sftp_config(entry: Entry) -> SFTPConfig | None:
        """Get the connection settings from the url and the fields of an entry."""
        parsed = urlparse(entry['url'])
        if parsed.scheme != 'sftp':
            logger.warning('Scheme does not match SFTP: {}', entry['url'])
            return None
        host_key = entry.get('host_key') or {}
        return SFTPConfig(
            host=parsed.hostname,
            port=parsed.port or DEFAULT_SFTP_PORT,
            username=parsed.username,
            password=parsed.password,
            private_key=entry.get('private_key'),
            private_key_pass=entry.get('private_key_pass'),
            key_type=host_key.get('key_type'),
            public_key=host_key.get('public_key'),
        )

    @classmethod
    async def _download_groups(cls, groups: dict[SFTPConfig, list[Entry]], config: dict) -> None:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_CONNECTIONS)

        async def download_group(sftp_config: SFTPConfig, entries: list[Entry]) -> None:
            async with semaphore:
                try:
                    async with sftp_session(
                        sftp_config,
                        socket_timeout_sec=config['socket_timeout_sec'],
                        connection_tries=config['connection_tries'],
                    ) as sftp:
                        await cls._download_entries(sftp, entries, config)
                except TaskAbort as e:
                    # Entries from other servers can still be downloaded
                    for entry in entries:
                        entry.fail(e.reason)

        await asyncio.gather(*[download_group(*group) for group in groups.items()])

    @classmethod
    async def _download_entries(cls, sftp: SFTPClient, entries: list[Entry], config: dict) -> None:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_ENTRIES)

        async def download_entry(entry: Entry) -> None:
            try:
                to = render_from_entry(config['to'], entry)
            except RenderError as e:
                logger.error('Could not render path: {}', config['to'])
                entry.fail(str(e))
                return
            remote_path = PurePosixPath(unquote(urlparse(entry['url']).path) or '.')
            async with semaphore:
                try:
                    await sftp.stat(remote_path)  # Fails if it doesn't exist
                    await cls._download(
                        sftp,
                        remote_path,
                        Path(to),
                        recursive=config['recursive'],
                        delete_origin=config['delete_origin'],
                    )
                except (OSError, asyncssh.Error) as e:
                    entry.fail(f'Failed to download {remote_path} ({e})')

        await asyncio.gather(*[download_entry(entry) for entry in entries])

    @classmethod
    async def _download(
        cls,
        sftp: SFTPClient,
        remote_path: PurePosixPath,
        to: Path,
        *,
        recursive: bool,
        delete_origin: bool,
    ) -> None:
        """Download a file or directory into the local directory `to`.

        With `delete_origin`, only things that have been downloaded are deleted. Of symlinks, only the link itself
        is deleted, never the target.
        """
        local_path = to / remote_path.name
        is_link = await sftp.islink(remote_path)
        if await sftp.isdir(remote_path):
            for name in sorted(await sftp.listdir(remote_path)):
                child = remote_path / name
                if name in {'.', '..'} or (not recursive and await sftp.isdir(child)):
                    continue
                await cls._download(
                    sftp,
                    child,
                    local_path,
                    recursive=recursive,
                    delete_origin=delete_origin and not is_link,
                )
            # `rmdir` only removes empty directories, so anything we didn't download is kept
            remove = sftp.unlink if is_link else sftp.rmdir
        elif await sftp.isfile(remote_path):
            to.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 Local and fast
            try:
                # Claims the file, in case another entry is being downloaded to the same path
                local_path.touch(exist_ok=False)
            except FileExistsError:
                logger.verbose(
                    'Skipping {} because destination file {} already exists.',
                    remote_path,
                    local_path,
                )
                return
            logger.verbose('Downloading file {} to {}', remote_path, local_path)
            try:
                await sftp.get(remote_path, local_path, follow_symlinks=True)
            except BaseException:
                logger.debug('Removing partially downloaded file {}', local_path)
                local_path.unlink(missing_ok=True)
                raise
            remove = sftp.unlink
        else:
            logger.warning('Skipping unknown file: {}', remote_path)
            return

        if delete_origin:
            try:
                await remove(remote_path)
            except asyncssh.Error as e:
                logger.warning('Did not delete {} ({})', remote_path, e)


@event('plugin.register')
def register_plugin() -> None:
    plugin.register(SftpDownload, 'sftp_download', api_ver=2)
