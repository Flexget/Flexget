from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from flexget import plugin
from flexget.task import TaskAbort

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from asyncssh import SFTPClient

try:
    import asyncssh

    logging.getLogger('asyncssh').setLevel(logging.ERROR)
except ImportError:
    asyncssh = None

logger = logger.bind(name='sftp')

DEFAULT_SFTP_PORT: int = 22
DEFAULT_CONNECT_TRIES: int = 3
DEFAULT_SOCKET_TIMEOUT_SEC: int = 15

HOST_KEY_SCHEMA: dict = {
    'type': 'object',
    'properties': {
        'key_type': {'type': 'string'},
        'public_key': {'type': 'string'},
    },
    'required': ['key_type', 'public_key'],
    'additionalProperties': False,
}


@dataclass(frozen=True)
class SFTPConfig:
    """Connection settings. Hashable, so that entries can be grouped by connection."""

    host: str
    port: int
    username: str | None
    password: str | None
    private_key: str | None
    private_key_pass: str | None
    key_type: str | None
    public_key: str | None

    @classmethod
    def from_task_config(cls, config: dict) -> SFTPConfig:
        host_key = config.get('host_key') or {}
        return cls(
            host=config['host'],
            port=config['port'],
            username=config['username'],
            password=config.get('password'),
            private_key=config.get('private_key'),
            private_key_pass=config.get('private_key_pass'),
            key_type=host_key.get('key_type'),
            public_key=host_key.get('public_key'),
        )

    def connect_kwargs(self, timeout: int) -> dict:
        kwargs = {
            'host': self.host,
            'port': self.port,
            'password': self.password,
            'connect_timeout': timeout,
            'login_timeout': timeout,
            # Without this, a transfer would wait forever for a server that has disappeared
            'keepalive_interval': timeout,
        }
        if self.username:
            kwargs['username'] = self.username
        if self.private_key:
            kwargs['client_keys'] = [self.private_key]
            kwargs['passphrase'] = self.private_key_pass
        elif self.password:
            # Do not use up the allowed authentication attempts on the default keys
            kwargs['client_keys'] = None
        if self.key_type and self.public_key:
            # This is only used for a single host, so there is no need to match the host name
            kwargs['known_hosts'] = f'* {self.key_type} {self.public_key}'.encode()
        # Otherwise `known_hosts` must be left out: asyncssh then uses `~/.ssh/known_hosts`, whereas
        # `None` would disable the verification of the server
        return kwargs


@asynccontextmanager
async def sftp_session(
    sftp_config: SFTPConfig, *, socket_timeout_sec: int, connection_tries: int
) -> AsyncIterator[SFTPClient]:
    """Connect to the server, and disconnect at the end.

    :raises TaskAbort: if the connection can't be established
    """
    if asyncssh is None:
        raise plugin.DependencyError(
            issued_by='sftp',
            missing='asyncssh',
            message='The sftp plugins require the `asyncssh` Python module.',
        )
    conn = await _connect(sftp_config, socket_timeout_sec, connection_tries)
    async with conn:
        try:
            sftp = await conn.start_sftp_client()
        except (OSError, asyncssh.Error) as e:
            raise TaskAbort(f'Failed to start SFTP on {sftp_config.host}: {e}') from e
        async with sftp:
            yield sftp


async def _connect(
    sftp_config: SFTPConfig, socket_timeout_sec: int, connection_tries: int
) -> asyncssh.SSHClientConnection:
    host = sftp_config.host
    tries = 0
    while True:
        logger.debug('Connecting to {}', host)
        try:
            return await asyncssh.connect(**sftp_config.connect_kwargs(socket_timeout_sec))
        except (asyncssh.PermissionDenied, asyncssh.HostKeyNotVerifiable) as e:
            # Trying again won't help
            raise TaskAbort(str(e)) from e
        except ValueError as e:
            raise TaskAbort(f'Invalid settings for {host}: {e}') from e
        except (OSError, asyncssh.Error) as e:
            tries += 1
            if tries >= connection_tries:
                raise TaskAbort(f'Failed to connect to {host}: {e}') from e
            wait = min(2**tries, 10)
            logger.warning(
                'Failed to connect to {} ({}); waiting {} seconds before retrying.', host, e, wait
            )
            await asyncio.sleep(wait)
