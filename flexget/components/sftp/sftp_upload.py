from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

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
from flexget.event import event
from flexget.utils.template import RenderError, render_from_entry

if TYPE_CHECKING:
    from flexget.entry import Entry
    from flexget.task import Task

with contextlib.suppress(ImportError):
    import asyncssh

logger = logger.bind(name='sftp_upload')

MAX_CONCURRENT_ENTRIES = 3


class SFTPUpload:
    """Upload files to a SFTP server. This plugin requires the asyncssh Python module and its dependencies.

    ==================    ======================================================================================
    Option                Description
    ==================    ======================================================================================
    host                  Host to connect to
    port                  Port the remote SSH server is listening on. Defaults to port 22.
    username              Username to log in as
    password              The password to use. Optional if a private key is provided.
    private_key           Path to the private key (if any) to log into the SSH server
    private_key_pass      Password for the private key (if needed)
    to                    Path to upload the file to; supports Jinja2 templating on the input entry. Fields such
                          as series_name must be populated prior to input into this plugin using
                          metainfo_series or similar.
    delete_origin         Indicates whether to delete the original file after a successful
                          upload.
    socket_timeout_sec    Socket timeout in seconds
    connection_tries      Number of times to attempt to connect before failing (default 3).
    host_key              Specifies a host key not already in known_hosts
    ==================    ======================================================================================

    Example::

      sftp_upload:
          host: example.com
          username: Username
          private_key: /Users/username/.ssh/id_rsa
          to: /TV/{{series_name}}/Series {{series_season}}
          delete_origin: False
    """

    schema = {
        'type': 'object',
        'properties': {
            'host': {'type': 'string'},
            'username': {'type': 'string'},
            'password': {'type': 'string'},
            'port': {'type': 'integer', 'default': DEFAULT_SFTP_PORT},
            'private_key': {'type': 'string'},
            'private_key_pass': {'type': 'string'},
            'to': {'type': 'string', 'default': '/'},
            'delete_origin': {'type': 'boolean', 'default': False},
            'host_key': HOST_KEY_SCHEMA,
            'socket_timeout_sec': {'type': 'integer', 'default': DEFAULT_SOCKET_TIMEOUT_SEC},
            'connection_tries': {'type': 'integer', 'default': DEFAULT_CONNECT_TRIES},
        },
        'additionalProperties': False,
        'required': ['host', 'username'],
    }

    @classmethod
    def on_task_output(cls, task: Task, config: dict) -> None:
        """Upload accepted entries to the specified SFTP server."""
        if task.accepted:
            asyncio.run(cls._upload_entries(list(task.accepted), config))

    @staticmethod
    async def _upload_entries(entries: list[Entry], config: dict) -> None:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_ENTRIES)
        # Entries can have the same destination, those must not be written at the same time
        locks: dict[PurePosixPath, asyncio.Lock] = defaultdict(asyncio.Lock)

        async def upload_entry(entry: Entry) -> None:
            if not entry.get('location'):
                entry.fail('Missing location field')
                return
            local_path = Path(entry['location'])
            if local_path.is_dir():  # noqa: ASYNC240 Local and fast
                logger.verbose('Skipping directory {}', local_path)
                return
            try:
                to = render_from_entry(config['to'], entry)
            except RenderError as e:
                logger.error('Could not render path: {}', config['to'])
                entry.fail(str(e))
                return
            remote_path = PurePosixPath(to) / local_path.name
            async with locks[remote_path], semaphore:
                logger.debug('Uploading file: {}', local_path)
                try:
                    await sftp.makedirs(to, exist_ok=True)
                    await sftp.put(local_path, remote_path, follow_symlinks=True)
                except (OSError, asyncssh.Error) as e:
                    entry.fail(f'Failed to upload {local_path} ({e})')
                    return
            logger.verbose('Successfully uploaded {} to {}', local_path, remote_path)
            if config['delete_origin']:
                try:
                    local_path.unlink()  # noqa: ASYNC240 Local and fast
                except OSError as e:
                    logger.warning('Failed to delete file {} ({})', local_path, e)

        async with sftp_session(
            SFTPConfig.from_task_config(config),
            socket_timeout_sec=config['socket_timeout_sec'],
            connection_tries=config['connection_tries'],
        ) as sftp:
            await asyncio.gather(*[upload_entry(entry) for entry in entries])


@event('plugin.register')
def register_plugin() -> None:
    plugin.register(SFTPUpload, 'sftp_upload', api_ver=2)
