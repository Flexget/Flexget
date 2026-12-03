from unittest import mock

import pytest

from flexget import plugin


@pytest.mark.online
@pytest.mark.require_optional_deps
class TestQbittorrent:
    config = """
        templates:
          global:
            accept_all: yes
            mock:
              - title: test magnet
                url: magnet:?xt=urn:btih:2a8959bed2be495bb0e3ea96f497d873d5faed05&dn=some.thing.720p
        tasks:
          default:
            qbittorrent: yes
          ratio_limit:
            qbittorrent:
              ratio_limit: 1.65
          seeding_time_limit:
            qbittorrent:
              seeding_time_limit: 1 day
          inactive_seeding_time_limit:
            qbittorrent:
              inactive_seeding_time_limit: 3 weeks
          incomplete_path:
            qbittorrent:
              incomplete_path: /tmp
          username_password:
            qbittorrent:
              username: admin
              password: flexgettest
          api_key:
            qbittorrent:
              api_key: qbt_FlexGetTestKey0000000000000
          wrong_api_key:
            qbittorrent:
              api_key: qbt_WrongKey00000000000000000000
          from_qbittorrent_api_key:
            template: no
            from_qbittorrent:
              host: localhost
              port: 8080
              api_key: qbt_FlexGetTestKey0000000000000
        """

    def test_default(self, execute_task):
        task = execute_task('default')
        assert task.accepted

    def test_ratio_limit(self, execute_task):
        task = execute_task('ratio_limit')
        assert task.accepted

    def test_seeding_time_limit(self, execute_task):
        task = execute_task('seeding_time_limit')
        assert task.accepted

    def test_inactive_seeding_time_limit(self, execute_task):
        task = execute_task('inactive_seeding_time_limit')
        assert task.accepted

    def test_incomplete_path(self, execute_task):
        task = execute_task('incomplete_path')
        assert task.accepted

    def test_username_password(self, execute_task, use_vcr):
        task = execute_task('username_password')
        assert task.accepted
        requests = use_vcr.requests if use_vcr else []
        assert all('Authorization' not in r.headers for r in requests)
        assert use_vcr is None or any(r.path.endswith('/auth/login') for r in requests)

    def test_api_key(self, execute_task, use_vcr):
        task = execute_task('api_key')
        assert task.accepted
        requests = use_vcr.requests if use_vcr else []
        assert all(
            r.headers.get('Authorization') == 'Bearer qbt_FlexGetTestKey0000000000000'
            for r in requests
        )
        assert not any(r.path.endswith('/auth/login') for r in requests)

    def test_wrong_api_key(self, execute_task):
        execute_task('wrong_api_key', abort=True)

    def test_from_qbittorrent_api_key(self, execute_task):
        task = execute_task('from_qbittorrent_api_key')
        assert task.all_entries


HASH = '2a8959bed2be495bb0e3ea96f497d873d5faed05'


class FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self.ok = status_code < 400
        self._json = json_data

    def json(self):
        return self._json


class FakeSession:
    """Stand-in for a requests session that speaks just enough qBittorrent Web API."""

    def __init__(self, torrents=(), unsupported=(), failing=()):
        self.torrents = list(torrents)
        self.unsupported = set(unsupported)
        self.failing = set(failing)
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append({'method': method, 'url': url, **kwargs})
        if url.endswith('/api/v2/app/webapiVersion'):
            return FakeResponse()
        if url.endswith('/api/v2/torrents/info'):
            hashes = kwargs['params']['hashes'].split('|')
            return FakeResponse(json_data=[t for t in self.torrents if t['hash'] in hashes])
        endpoint = url.rsplit('/', 1)[-1]
        if endpoint in self.unsupported:
            return FakeResponse(404)
        if endpoint in self.failing:
            return FakeResponse(500)
        return FakeResponse()

    def urls(self):
        return [request['url'] for request in self.requests]


class TestQbittorrentActions:
    """Offline tests for the torrent control actions, qBittorrent is replaced by a fake session."""

    config = """
        templates:
          global:
            accept_all: yes
            mock:
              - title: test torrent
                url: magnet:?xt=urn:btih:2a8959bed2be495bb0e3ea96f497d873d5faed05&dn=some.thing
        tasks:
          add:
            qbittorrent: yes
          pause:
            qbittorrent:
              action: pause
          resume:
            qbittorrent:
              action: resume
          recheck:
            qbittorrent:
              action: recheck
          reannounce:
            qbittorrent:
              action: reannounce
          remove:
            qbittorrent:
              action: remove
          purge:
            qbittorrent:
              action: purge
    """

    @pytest.fixture
    def qbt_instance(self, manager):
        return plugin.get_plugin_by_name('qbittorrent').instance

    @staticmethod
    def run_task(execute_task, qbt_instance, session, task_name, **kwargs):
        with mock.patch.object(qbt_instance, 'session', session):
            return execute_task(task_name, **kwargs)

    def test_add_is_the_default_action(self, execute_task, qbt_instance):
        session = FakeSession()
        self.run_task(execute_task, qbt_instance, session, 'add')
        assert session.urls()[-1].endswith('/api/v2/torrents/add')

    @pytest.mark.parametrize(
        ('task_name', 'endpoint', 'extra_data'),
        [
            ('pause', 'stop', {}),
            ('resume', 'start', {}),
            ('recheck', 'recheck', {}),
            ('reannounce', 'reannounce', {}),
            ('remove', 'delete', {'deleteFiles': 'false'}),
            ('purge', 'delete', {'deleteFiles': 'true'}),
        ],
    )
    def test_action(self, execute_task, qbt_instance, task_name, endpoint, extra_data):
        session = FakeSession(torrents=[{'hash': HASH, 'name': 'test torrent'}])
        self.run_task(execute_task, qbt_instance, session, task_name)
        action_requests = [
            request
            for request in session.requests
            if request['url'].endswith(f'/api/v2/torrents/{endpoint}')
        ]
        assert len(action_requests) == 1
        assert action_requests[0]['method'] == 'post'
        assert action_requests[0]['data'] == {'hashes': HASH, **extra_data}

    @pytest.mark.parametrize(
        ('task_name', 'unsupported', 'endpoint'),
        [('pause', {'stop'}, 'pause'), ('resume', {'start'}, 'resume')],
    )
    def test_old_api_endpoint_fallback(
        self, execute_task, qbt_instance, task_name, unsupported, endpoint
    ):
        """Older qBittorrent versions use pause/resume instead of stop/start."""
        session = FakeSession(torrents=[{'hash': HASH}], unsupported=unsupported)
        self.run_task(execute_task, qbt_instance, session, task_name)
        assert session.urls()[-1].endswith(f'/api/v2/torrents/{endpoint}')

    def test_torrent_not_loaded(self, execute_task, qbt_instance, caplog):
        session = FakeSession()
        self.run_task(execute_task, qbt_instance, session, 'remove')
        assert session.urls()[-1].endswith('/api/v2/torrents/info')
        assert 'because it is not loaded in qBittorrent' in caplog.text

    def test_test_mode(self, execute_task, qbt_instance, caplog):
        session = FakeSession(torrents=[{'hash': HASH}])
        self.run_task(execute_task, qbt_instance, session, 'remove', options={'test': True})
        assert not any(url.endswith('/torrents/delete') for url in session.urls())
        assert 'Would remove test torrent in qBittorrent.' in caplog.text

    def test_unknown_info_hash(self, execute_task, qbt_instance, caplog):
        session = FakeSession()
        self.run_task(
            execute_task,
            qbt_instance,
            session,
            'adhoc',
            options={'test': True},
            config="""
                mock:
                  - {title: 'no hash', url: 'http://example.com/test.torrent'}
                accept_all: yes
                qbittorrent:
                  action: remove
            """,
        )
        assert not any('/torrents/delete' in url for url in session.urls())
        assert 'torrent info hash is unknown' in caplog.text

    def test_action_failure_fails_entry(self, execute_task, qbt_instance):
        session = FakeSession(torrents=[{'hash': HASH}], failing={'delete'})
        task = self.run_task(
            execute_task,
            qbt_instance,
            session,
            'adhoc',
            config="""
                mock:
                  - title: test torrent
                    url: magnet:?xt=urn:btih:2a8959bed2be495bb0e3ea96f497d873d5faed05
                accept_all: yes
                retry_failed: no
                qbittorrent:
                  action: remove
            """,
        )
        assert len(task.failed) == 1
        assert 'Failed to remove test torrent in qBittorrent' in task.failed[0]['reason']
