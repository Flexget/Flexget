"""Cases in which the sftp plugins could trust the wrong server, lose data, or hide a failure."""

from __future__ import annotations

import socket
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from flexget import plugin
from flexget.components.sftp import base
from flexget.components.sftp.base import SFTPConfig
from flexget.config_schema import process_config
from flexget.plugin import DependencyError
from flexget.task import TaskAbort

if TYPE_CHECKING:
    from .sftp_test_server import TestSFTPFileSystem

asyncssh = pytest.importorskip('asyncssh')

pytestmark = [pytest.mark.require_optional_deps, pytest.mark.xdist_group(name='sftp')]

HOST_KEY_FILE = Path(__file__).parents[2] / 'tests/sftp/test_sftp_server.key'
URL = 'sftp://test_user:test_pass@127.0.0.1:40022'
HOME_URL = f'{URL}/home/test_user'


def host_key() -> dict:
    public_key = asyncssh.read_private_key(HOST_KEY_FILE).export_public_key().decode()
    return dict(zip(['key_type', 'public_key'], public_key.split()[:2], strict=True))


class TestSftpRegressions:
    config = 'tasks: {}'

    @pytest.fixture(autouse=True)
    def home(self, tmp_path: Path, monkeypatch) -> Path:
        """Don't use the `~/.ssh` of whoever runs the tests."""
        home = tmp_path / 'local_home'
        (home / '.ssh').mkdir(parents=True)
        monkeypatch.setenv('HOME', str(home))
        monkeypatch.setenv('USERPROFILE', str(home))
        monkeypatch.delenv('SSH_AUTH_SOCK', raising=False)
        return home

    @pytest.fixture
    def sftp_fs(self, sftp) -> TestSFTPFileSystem:
        return sftp.start()

    @pytest.fixture
    def run(self, manager, execute_task):
        def run(**task):
            for name, config in task.items():
                # Sets the defaults
                assert not process_config(config, plugin.get_plugin_by_name(name).schema)
            # `retry_failed` would rerun the task, which clears the failed entries
            manager.config['tasks']['test'] = {**task, 'disable': 'retry_failed'}
            return execute_task('test')

        return run

    @pytest.fixture
    def list_(self, run):
        def list_(**config):
            defaults = {
                'host': '127.0.0.1',
                'port': 40022,
                'username': 'test_user',
                'password': 'test_pass',
                'host_key': host_key(),
                'socket_timeout_sec': 5,
                'connection_tries': 1,
            }
            config = {k: v for k, v in {**defaults, **config}.items() if v is not None}
            return run(sftp_list=config)

        return list_

    @pytest.fixture
    def download(self, run, tmp_path: Path):
        def download(*urls: str, accept: bool = True, **config):
            return run(
                mock=[
                    {'title': f'{i} {url}', 'url': url, 'host_key': host_key()}
                    for i, url in enumerate(urls)
                ],
                accept_all=accept,
                sftp_download={
                    'to': str(tmp_path / 'downloads'),
                    'socket_timeout_sec': 5,
                    'connection_tries': 1,
                    **config,
                },
            )

        return download

    @pytest.fixture
    def upload(self, run):
        def upload(*locations: Path, **config):
            return run(
                mock=[
                    {'title': str(path), 'url': f'file://{path}', 'location': str(path)}
                    for path in locations
                ],
                accept_all=True,
                sftp_upload={
                    'host': '127.0.0.1',
                    'port': 40022,
                    'username': 'test_user',
                    'password': 'test_pass',
                    'host_key': host_key(),
                    'to': 'uploaded',
                    'connection_tries': 1,
                    **config,
                },
            )

        return upload

    # Connecting

    def test_unknown_server_is_rejected(self, list_, sftp_fs):
        with pytest.raises(TaskAbort, match='Host key is not trusted'):
            list_(host_key=None)

    def test_wrong_host_key_is_rejected(self, list_, sftp_fs):
        other = asyncssh.generate_private_key('ssh-rsa').export_public_key().decode().split()
        with pytest.raises(TaskAbort, match='Host key is not trusted'):
            list_(host_key={'key_type': other[0], 'public_key': other[1]})

    def test_known_hosts_is_used(self, list_, sftp_fs, home: Path):
        sftp_fs.create_file('file.mkv')
        key = host_key()
        (home / '.ssh/known_hosts').write_text(
            f'[127.0.0.1]:40022 {key["key_type"]} {key["public_key"]}\n'
        )
        assert len(list_(host_key=None).entries) == 1

    @pytest.mark.parametrize('port', [None, 2222])
    def test_host_key_matches_on_any_port(self, port):
        # asyncssh looks up the default port as `None`
        config = SFTPConfig('example.com', port or 22, 'user', 'pass', None, None, **host_key())
        known_hosts = asyncssh.import_known_hosts(config.connect_kwargs(5)['known_hosts'].decode())
        assert known_hosts.match('example.com', '', port)[0]

    def test_default_keys_are_used_without_password(self):
        config = SFTPConfig('example.com', 22, 'user', None, None, None, None, None)
        # `None` would disable key authentication
        assert 'client_keys' not in config.connect_kwargs(5)

    def test_refused_connection_is_retried(self, list_, monkeypatch):
        waits = []

        async def sleep(seconds):
            waits.append(seconds)

        monkeypatch.setattr(base, 'asyncio', SimpleNamespace(sleep=sleep))
        with pytest.raises(TaskAbort, match='Failed to connect to'):
            list_(connection_tries=3)
        assert len(waits) == 2

    def test_missing_dependency(self, list_, monkeypatch):
        monkeypatch.setattr(base, 'asyncssh', None)
        with pytest.raises((DependencyError, TaskAbort), match='asyncssh'):
            list_()

    # sftp_list

    def test_list_continues_after_dangling_symlink(self, list_, sftp_fs):
        for i in range(5):
            sftp_fs.create_file(f'file{i}')
            (sftp_fs.home() / f'link{i}').symlink_to('does_not_exist')
        assert {e['title'] for e in list_().entries} == {f'file{i}' for i in range(5)}

    @pytest.mark.parametrize('recursive', [True, False])
    def test_list_directory_size(self, list_, sftp_fs, recursive):
        sftp_fs.create_file('dir/file', 10)
        sftp_fs.create_file('dir/nested/file', 5)
        task = list_(files_only=False, dirs_only=True, recursive=recursive)
        assert task.find_entry(title='dir')['content_size'] == 15
        assert len(task.entries) == (2 if recursive else 1)

    def test_list_continues_after_missing_directory(self, list_, sftp_fs):
        sftp_fs.create_file('dir/file')
        assert len(list_(dirs=['missing', 'dir']).entries) == 1

    def test_list_aborts_when_connection_is_lost(self, list_, sftp_fs, monkeypatch):
        sftp_fs.create_file('file')

        async def scandir(self, path):
            raise asyncssh.SFTPConnectionLost('gone')
            yield

        monkeypatch.setattr(asyncssh.SFTPClient, 'scandir', scandir)
        with pytest.raises(TaskAbort, match='Lost connection'):
            list_()

    # sftp_download

    def test_download_only_accepted(self, download, sftp_fs, tmp_path: Path):
        remote = sftp_fs.create_file('file')
        download(f'{HOME_URL}/file', accept=False, delete_origin=True)
        assert remote.exists()
        assert not (tmp_path / 'downloads').exists()

    def test_download_keeps_existing_file(self, download, sftp_fs, tmp_path: Path):
        remote = sftp_fs.create_file('file', 10)
        local = tmp_path / 'downloads/file'
        local.parent.mkdir()
        local.write_text('local')
        download(f'{HOME_URL}/file', delete_origin=True)
        assert local.read_text() == 'local'
        assert remote.exists()

    def test_download_same_name(self, download, sftp_fs, tmp_path: Path):
        remotes = [sftp_fs.create_file(f'{d}/file', 10) for d in 'ab']
        download(f'{HOME_URL}/a/file', f'{HOME_URL}/b/file', delete_origin=True)
        assert (tmp_path / 'downloads/file').stat().st_size == 10
        # Only one of them was downloaded, so the other one must still be there
        assert sum(remote.exists() for remote in remotes) == 1

    def test_download_directory_not_recursive(self, download, sftp_fs, tmp_path: Path):
        sftp_fs.create_file('dir/file')
        nested = sftp_fs.create_file('dir/nested/file')
        task = download(f'{HOME_URL}/dir', recursive=False, delete_origin=True)
        assert not task.failed
        assert (tmp_path / 'downloads/dir/file').exists()
        assert not (tmp_path / 'downloads/dir/nested').exists()
        assert nested.exists()

    def test_download_deletes_only_what_was_downloaded(
        self, download, sftp_fs, tmp_path: Path, monkeypatch
    ):
        remote = sftp_fs.create_file('dir/file')
        get = asyncssh.SFTPClient.get

        async def get_while_file_is_added(self, *args, **kwargs):
            await get(self, *args, **kwargs)
            sftp_fs.create_file('dir/new')

        monkeypatch.setattr(asyncssh.SFTPClient, 'get', get_while_file_is_added)
        download(f'{HOME_URL}/dir', delete_origin=True)
        assert (tmp_path / 'downloads/dir/file').exists()
        assert not remote.exists()
        assert (remote.parent / 'new').exists()

    def test_download_directory_symlink_deletes_link_only(self, download, sftp_fs, tmp_path: Path):
        target = sftp_fs.create_file('/target/file')
        link = sftp_fs.create_symlink('link', target.parent)
        download(f'{HOME_URL}/link', delete_origin=True)
        assert (tmp_path / 'downloads/link/file').exists()
        assert target.exists()
        assert not link.is_symlink()

    def test_download_failure_leaves_no_partial_file(
        self, download, sftp_fs, tmp_path: Path, monkeypatch
    ):
        remote = sftp_fs.create_file('file')

        async def get(self, remote_path, local_path, **kwargs):
            Path(local_path).write_text('partial')  # noqa: ASYNC240
            raise asyncssh.SFTPConnectionLost('gone')

        monkeypatch.setattr(asyncssh.SFTPClient, 'get', get)
        task = download(f'{HOME_URL}/file', delete_origin=True)
        assert len(task.failed) == 1
        assert not (tmp_path / 'downloads/file').exists()
        assert remote.exists()

    def test_download_unreachable_server_only_fails_its_own_entries(
        self, download, sftp_fs, tmp_path: Path
    ):
        sftp_fs.create_file('file')
        with socket.socket() as unused:
            unused.bind(('127.0.0.1', 0))  # Not listening, so connections are refused
            dead = f'sftp://test_user@127.0.0.1:{unused.getsockname()[1]}'
            task = download(*[f'{dead}/{i}' for i in range(5)], f'{HOME_URL}/file')
        assert len(task.failed) == 5
        assert len(task.accepted) == 1
        assert (tmp_path / 'downloads/file').exists()

    # sftp_upload

    def test_upload_delete_origin_keeps_symlink_target(self, upload, sftp_fs, tmp_path: Path):
        target = tmp_path / 'target'
        target.write_text('content')
        link = tmp_path / 'link'
        link.symlink_to(target)
        upload(link, delete_origin=True)
        assert (sftp_fs.home() / 'uploaded/link').read_text() == 'content'
        assert target.exists()
        assert not link.is_symlink()

    def test_upload_skips_directory(self, upload, sftp_fs, tmp_path: Path):
        file = tmp_path / 'dir/file'
        file.parent.mkdir()
        file.touch()
        upload(file.parent, delete_origin=True)
        assert file.exists()
        assert not (sftp_fs.home() / 'uploaded/dir').exists()

    def test_upload_many(self, upload, sftp_fs, tmp_path: Path):
        files = [tmp_path / f'file{i}' for i in range(10)]
        for file in files:
            file.write_text(file.name)
        task = upload(*files, tmp_path / 'missing')
        assert [e['title'] for e in task.failed] == [str(tmp_path / 'missing')]
        for file in files:
            assert (sftp_fs.home() / 'uploaded' / file.name).read_text() == file.name
