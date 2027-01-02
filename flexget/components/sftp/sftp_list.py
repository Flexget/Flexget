from __future__ import annotations

import asyncio
import contextlib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import quote, urljoin

from loguru import logger

from flexget import plugin
from flexget.components.sftp.base import (
    DEFAULT_CONNECT_TRIES,
    DEFAULT_SFTP_PORT,
    DEFAULT_SOCKET_TIMEOUT_SEC,
    HOST_KEY_SCHEMA,
    SFTPConfig,
    sftp_session,
)
from flexget.config_schema import one_or_more
from flexget.entry import Entry
from flexget.event import event
from flexget.task import TaskAbort

if TYPE_CHECKING:
    from asyncssh import SFTPClient

    from flexget.task import Task

with contextlib.suppress(ImportError):
    import asyncssh

logger = logger.bind(name='sftp_list')

MAX_CONCURRENT_REQUESTS = 256


class SftpList:
    """Generate entries from SFTP. This plugin requires the asyncssh Python module and its dependencies.

    Configuration options

    ==================    ========================================================================
    Option                Description
    ==================    ========================================================================
    host                  Host to connect to.
    port                  Port the remote SSH server is listening on (default 22).
    username              Username to log in as.
    password              The password to use. Optional if a private key is provided.
    private_key           Path to the private key (if any) to log into the SSH server.
    private_key_pass      Password for the private key (if needed).
    recursive             Indicates whether the listing should be recursive.
    get_size              Indicates whether to calculate the size of the remote file/directory.
                          WARNING: This can be very slow when computing the size of directories!
    files_only            Indicates whether to omit directories from the results.
    dirs_only             Indicates whether to omit files from the results.
    dirs                  List of directories to list.
    socket_timeout_sec    Socket timeout in seconds (default 15 seconds).
    connection_tries      Number of times to attempt to connect before failing (default 3).
    host_key              Specifies a host key not already in known_hosts
    ==================    ========================================================================

    Example::

      sftp_list:
          host: example.com
          username: Username
          private_key: /Users/username/.ssh/id_rsa
          recursive: False
          get_size: True
          files_only: False
          dirs:
              - '/path/to/list/'
              - '/another/path/'
    """

    schema = {
        'type': 'object',
        'properties': {
            'host': {'type': 'string'},
            'username': {'type': 'string'},
            'password': {'type': 'string'},
            'port': {'type': 'integer', 'default': DEFAULT_SFTP_PORT},
            'files_only': {'type': 'boolean', 'default': True},
            'dirs_only': {'type': 'boolean', 'default': False},
            'recursive': {'type': 'boolean', 'default': False},
            'get_size': {'type': 'boolean', 'default': True},
            'private_key': {'type': 'string'},
            'private_key_pass': {'type': 'string'},
            'dirs': one_or_more({'type': 'string', 'default': '.'}),
            'socket_timeout_sec': {'type': 'integer', 'default': DEFAULT_SOCKET_TIMEOUT_SEC},
            'connection_tries': {'type': 'integer', 'default': DEFAULT_CONNECT_TRIES},
            'host_key': HOST_KEY_SCHEMA,
        },
        'additionalProperties': False,
        'required': ['host', 'username'],
    }

    @classmethod
    def on_task_input(cls, task: Task, config: dict) -> list[Entry]:
        """Input task handler."""
        if config['files_only'] and config['dirs_only']:
            logger.warning(
                'Both files_only and dirs_only are set. This will result in no entries being discovered.'
            )
        return asyncio.run(cls._list(config))

    @staticmethod
    async def _list(config: dict) -> list[Entry]:
        sftp_config = SFTPConfig.from_task_config(config)
        dirs = config['dirs']
        if isinstance(dirs, str):
            dirs = [dirs]
        async with sftp_session(
            sftp_config,
            socket_timeout_sec=config['socket_timeout_sec'],
            connection_tries=config['connection_tries'],
        ) as sftp:
            lister = SFTPLister(
                sftp,
                sftp_config,
                files_only=config['files_only'],
                dirs_only=config['dirs_only'],
                recursive=config['recursive'],
                get_size=config['get_size'],
            )
            try:
                results = await asyncio.gather(*[lister.list_root(d) for d in dirs])
            except (
                asyncssh.ConnectionLost,
                asyncssh.SFTPConnectionLost,
                asyncssh.SFTPNoConnection,
            ) as e:
                # An incomplete list must not look like a complete one
                raise TaskAbort(f'Lost connection to {sftp_config.host}: {e}') from e
        return [entry for entries in results for entry in entries]


class SFTPLister:
    def __init__(
        self,
        sftp: SFTPClient,
        sftp_config: SFTPConfig,
        *,
        files_only: bool,
        dirs_only: bool,
        recursive: bool,
        get_size: bool,
    ):
        self.sftp = sftp
        self.sftp_config = sftp_config
        self.files_only = files_only
        self.dirs_only = dirs_only
        self.recursive = recursive
        self.get_size = get_size
        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        login = sftp_config.username
        if sftp_config.password:
            login += f':{sftp_config.password}'
        port = '' if sftp_config.port == DEFAULT_SFTP_PORT else f':{sftp_config.port}'
        self.url_prefix = f'sftp://{login}@{sftp_config.host}{port}/'

    async def list_root(self, directory: str) -> list[Entry]:
        try:
            path = PurePosixPath(await self.sftp.realpath(directory))
        except (asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection):
            raise
        except asyncssh.Error as e:
            logger.warning('Failed to open {} ({})', directory, e)
            return []
        entries, _ = await self._scan(path, create_entries=True)
        return entries

    async def _scan(
        self, directory: PurePosixPath, *, create_entries: bool
    ) -> tuple[list[Entry], int]:
        """Return the entries in a directory, and the total size of the files in it.

        :param create_entries: `False` if only the size is needed
        """
        entries: list[Entry] = []
        total_size = 0
        subdirs: list[PurePosixPath] = []
        try:
            async with self.semaphore:
                async for item in self.sftp.scandir(directory):
                    if item.filename in {'.', '..'}:
                        continue
                    path = directory / item.filename
                    attrs = item.attrs
                    if attrs.type in {
                        asyncssh.FILEXFER_TYPE_SYMLINK,
                        asyncssh.FILEXFER_TYPE_UNKNOWN,
                    }:
                        try:
                            attrs = await self.sftp.stat(path)
                        except (asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection):
                            raise
                        except asyncssh.SFTPError as e:
                            logger.warning('Skipping {} ({})', path, e)
                            continue
                    if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
                        subdirs.append(path)
                    elif attrs.type == asyncssh.FILEXFER_TYPE_REGULAR:
                        size = attrs.size or 0
                        total_size += size
                        if create_entries and not self.dirs_only:
                            entries.append(self._create_entry(path, size))
                    else:
                        logger.warning('Skipping unknown file: {}', path)
        except (asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection):
            raise
        except asyncssh.Error as e:
            logger.warning('Failed to list {} ({})', directory, e)

        # The size of a directory requires a scan of its content, even if that content isn't listed
        if self.recursive or (self.get_size and not self.files_only):
            results = await asyncio.gather(*[
                self._scan(subdir, create_entries=create_entries and self.recursive)
                for subdir in subdirs
            ])
        else:
            results = [([], 0)] * len(subdirs)
        for subdir, (sub_entries, sub_size) in zip(subdirs, results, strict=True):
            total_size += sub_size
            if create_entries and not self.files_only:
                entries.append(self._create_entry(subdir, sub_size))
            entries.extend(sub_entries)
        return entries, total_size

    def _create_entry(self, path: PurePosixPath, size: int) -> Entry:
        config = self.sftp_config
        entry = Entry(title=path.name, url=urljoin(self.url_prefix, quote(str(path))))
        if config.private_key:
            entry['private_key'] = config.private_key
            if config.private_key_pass:
                entry['private_key_pass'] = config.private_key_pass
        if config.key_type and config.public_key:
            entry['host_key'] = {'key_type': config.key_type, 'public_key': config.public_key}
        if self.get_size:
            entry['content_size'] = size
        return entry


@event('plugin.register')
def register_plugin() -> None:
    plugin.register(SftpList, 'sftp_list', api_ver=2)
