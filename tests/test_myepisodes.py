"""Tests for the MyEpisodes plugins.

The online tests replay cassettes recorded from a dedicated FlexGet test account on
myepisodes.com. Never record them with a personal account. The test account follows
The Simpsons (10), Firefly (112), Dark Matter (2024) (27584) and The Office (US) (834),
and has dismissed Battlestar Galactica (1978) (463).

The test account is registered to flexget@sharklasers.com, a public Guerrilla Mail inbox:
reset its password from there to sign in and create a key. Keep the shows above as they are,
or the tests will need updating.

NOTE: This is a public account: anyone can read that inbox, take over the account or change its
shows, so re-recording may break at any time. Sharing an account like this is likely a bad
practice, don't copy it for other tests. Replaying the existing cassettes is not affected.

To record, delete the cassettes and set ``MYEPISODES_TEST_API_KEY`` to a ``write`` key of the
test account. The key is replaced by :data:`PLACEHOLDER_KEY` before the cassettes are
written. Check that it is not in ``tests/cassettes/test_myepisodes.*`` before committing.
"""

import os
from unittest import mock

import pytest

from flexget import config_schema
from flexget.components.myepisodes.api_myepisodes import (
    API_KEY_MESSAGE,
    MyEpisodesApi,
    MyEpisodesError,
    build_schema,
)
from flexget.components.myepisodes.db import MyEpisodesInfo
from flexget.components.myepisodes.myepisodes import select_show
from flexget.entry import Entry
from flexget.manager import Session
from flexget.utils.requests import RequestException

from .conftest import vcr

# The key used in the cassettes. Only set the real key, in the environment, while recording.
PLACEHOLDER_KEY = 'myeps_FlexGetTestKey0000000000000'
RECORDING_KEY = os.environ.get('MYEPISODES_TEST_API_KEY')
API_KEY = RECORDING_KEY or PLACEHOLDER_KEY
BAD_KEY = 'myeps_FlexGetRevokedKey0000000000'


@pytest.fixture(autouse=True)
def scrub_recording_key(monkeypatch):
    """Replace the real key with the placeholder in requests written to the cassettes."""
    if not RECORDING_KEY:
        return
    original = vcr.before_record_request

    def scrub(request):
        request = original(request) if original else request
        auth = request.headers.get('Authorization')
        if auth:
            request.headers['Authorization'] = auth.replace(RECORDING_KEY, PLACEHOLDER_KEY)
        return request

    monkeypatch.setattr(vcr, 'before_record_request', scrub)


def requests_to(cassette, method, path):
    """Return the requests in the cassette with this method, whose path starts with ``path``."""
    return [r for r in cassette.requests if r.method == method and r.path.startswith(f'/v1{path}')]


def marked(cassette):
    return [r.path.removeprefix('/v1') for r in requests_to(cassette, 'PUT', '/me/episodes/')]


def searched(cassette):
    return [dict(r.query)['search'] for r in requests_to(cassette, 'GET', '/shows')]


# --- Offline ---


def test_username_password_explains_api_key():
    errors = config_schema.process_config({'username': 'a', 'password': 'b'}, build_schema())
    assert errors
    assert all(e.message == API_KEY_MESSAGE for e in errors)


class TestSelectShow:
    SHOWS = [
        {'showid': 201, 'showname': 'Qux Show', 'external': {'tvmaze': 9001, 'thetvdb': 7001}},
        {'showid': 202, 'showname': 'Qux Show', 'external': {'tvmaze': 9002, 'thetvdb': 7002}},
        {'showid': 203, 'showname': 'Quux', 'external': None},
    ]

    @pytest.mark.parametrize(
        ('fields', 'showid'),
        [
            ({'tvmaze_series_id': 9002}, 202),
            ({'tvdb_id': 7001}, 201),
            ({'tvdb_id': 9999}, None),
            ({}, None),
        ],
    )
    def test_identical_names(self, fields, showid):
        entry = Entry(title='x', url='mock://x', series_name='Qux Show', **fields)
        assert select_show(entry, self.SHOWS) == showid

    def test_name_ignores_only_case_and_spaces(self):
        assert select_show(Entry(title='x', url='x', series_name='  quux '), self.SHOWS) == 203
        assert select_show(Entry(title='x', url='x', series_name='Quux 2'), self.SHOWS) is None

    def test_different_external_id_is_not_matched_by_name(self):
        entry = Entry(title='x', url='x', series_name='Qux Show', tvdb_id=9999)
        assert select_show(entry, self.SHOWS[:1], followed={201}) is None

    def test_followed_show_preferred_without_external_match(self):
        shows = [{'showid': i, 'showname': 'Qux Show', 'external': None} for i in (201, 202)]
        entry = Entry(title='x', url='x', series_name='Qux Show', tvdb_id=9999)
        assert select_show(entry, shows, followed={202}) == 202


class TestApi:
    """API client behaviour that can't be recorded, with a mock session."""

    @pytest.fixture
    def session(self):
        return mock.Mock()

    def test_key_only_in_auth(self, session):
        """FlexGet logs request arguments at debug level: the key must not be in them."""
        session.request.return_value = mock.Mock(status_code=200, content=b'')
        MyEpisodesApi(API_KEY, session=session).search_shows('Quux')
        kwargs = session.request.call_args.kwargs
        assert API_KEY not in repr(kwargs)
        request = mock.Mock(headers={})
        kwargs['auth'](request)
        assert request.headers['Authorization'] == f'Bearer {API_KEY}'

    def test_rate_limit_retries_once(self, session):
        session.request.return_value = mock.Mock(
            status_code=429, headers={'Retry-After': '3600'}, content=b''
        )
        with (
            mock.patch('flexget.components.myepisodes.api_myepisodes.time.sleep') as sleep,
            pytest.raises(MyEpisodesError, match='HTTP 429'),
        ):
            MyEpisodesApi(API_KEY, session=session).search_shows('Quux')
        assert session.request.call_count == 2
        # The wait asked for is capped
        sleep.assert_called_once_with(30)

    def test_non_json_error(self, session):
        session.request.return_value = mock.Mock(
            status_code=500, content=b'oops', json=mock.Mock(side_effect=ValueError)
        )
        with pytest.raises(MyEpisodesError, match='HTTP 500'):
            MyEpisodesApi(API_KEY, session=session).search_shows('Quux')

    def test_network_error(self, session):
        session.request.side_effect = RequestException('boom')
        with pytest.raises(MyEpisodesError, match='boom'):
            MyEpisodesApi(API_KEY, session=session).search_shows('Quux')


class TestOffline:
    """Plugin paths that need no request (any request fails a test without the online mark)."""

    config = f"""
        templates:
          global:
            accept_all: yes
            myepisodes:
              api_key: {API_KEY}
        tasks:
          cached:
            mock:
              - {{title: 'Foo.Show.S01E01', series_name: 'Foo Show', series_season: 1, series_episode: 1}}
          invalid_id:
            mock:
              - {{title: 'Foo.Show.S01E01', series_name: 'Foo Show', series_season: 1, series_episode: 1, myepisodes_id: 'abc'}}
          missing_fields:
            mock:
              - {{title: 'Foo', series_name: 'Foo'}}
          unexpected_data:
            mock:
              - {{title: 'Foo.Show.S01E01', series_name: 'Foo Show', series_season: 1, series_episode: 1}}
              - {{title: 'Bar.S01E01', series_name: 'Bar', series_season: 1, series_episode: 1, myepisodes_id: 102}}
          same_name:
            mock:
              - {{title: 'Qux.Show.S01E01', series_name: 'Qux Show', series_season: 1, series_episode: 1, tvdb_id: 7002}}
              - {{title: 'Qux.Show.S01E02', series_name: 'Qux Show', series_season: 1, series_episode: 2, tvdb_id: 7002}}
          list:
            template: no
            myepisodes_list:
              api_key: {API_KEY}
    """

    def test_db_cache_used(self, execute_task, caplog):
        with Session() as session:
            session.add(MyEpisodesInfo('foo show', 555))
        execute_task('cached', options={'test': True})
        assert 'myepisodes id 555' in caplog.text

    def test_invalid_user_id(self, execute_task, caplog):
        execute_task('invalid_id')
        assert 'Invalid myepisodes_id `abc`' in caplog.text

    def test_missing_fields(self, execute_task, caplog):
        execute_task('missing_fields')
        assert "Can't mark entry `Foo`" in caplog.text

    def test_unexpected_show_data_skipped(self, execute_task, caplog):
        shows = [{'showid': 106, 'showname': 1999}, {'showid': 101, 'showname': 'Foo'}]
        with mock.patch.object(MyEpisodesApi, 'iter_my_shows', return_value=shows):
            task = execute_task('list')
        assert [e['myepisodes_id'] for e in task.all_entries] == [101]
        assert 'Skipping MyEpisodes show that could not be read' in caplog.text

    def test_unexpected_error_continues(self, execute_task, caplog):
        shows = [{'showid': 'not-a-number', 'showname': 'Foo Show'}]
        with (
            mock.patch.object(MyEpisodesApi, 'iter_my_shows', return_value=shows),
            mock.patch.object(MyEpisodesApi, 'mark_acquired') as mark_acquired,
        ):
            execute_task('unexpected_data')
        mark_acquired.assert_called_once_with(102, 1, 1)
        assert 'Could not mark `Foo.Show.S01E01` as acquired' in caplog.text

    @pytest.mark.parametrize('followed', [(201,), (201, 202)])
    def test_external_id_beats_name(self, execute_task, caplog, followed):
        """A followed or remembered show of the same name is not used if the id says otherwise."""
        with Session() as session:
            session.add(MyEpisodesInfo('qux show', 201))
        shows = [{'showid': i, 'showname': 'Qux Show'} for i in followed]
        with (
            mock.patch.object(MyEpisodesApi, 'iter_my_shows', return_value=shows),
            mock.patch.object(
                MyEpisodesApi, 'search_shows', return_value=TestSelectShow.SHOWS
            ) as search,
            mock.patch.object(MyEpisodesApi, 'mark_acquired') as mark_acquired,
        ):
            execute_task('same_name')
        search.assert_called_once_with('Qux Show')
        if 202 in followed:
            assert mark_acquired.call_args_list == [mock.call(202, 1, 1), mock.call(202, 1, 2)]
        else:
            mark_acquired.assert_not_called()
            assert '(myepisodes id 202) is not in your' in caplog.text
        with Session() as session:
            assert session.query(MyEpisodesInfo).one().myepisodes_id == 201

    def test_dismissed_show_not_marked(self, execute_task, caplog):
        show = {'showid': 101, 'showname': 'Foo Show'}
        with (
            mock.patch.object(
                MyEpisodesApi, 'iter_my_shows', return_value=[{**show, 'ignored': True}]
            ),
            mock.patch.object(MyEpisodesApi, 'search_shows', return_value=[show]),
            mock.patch.object(MyEpisodesApi, 'mark_acquired') as mark_acquired,
        ):
            execute_task('cached')
        mark_acquired.assert_not_called()
        assert '(myepisodes id 101) is not in your' in caplog.text

    def test_rate_limit_stops(self, execute_task, caplog):
        with (
            mock.patch.object(MyEpisodesApi, 'iter_my_shows', return_value=[]),
            mock.patch.object(
                MyEpisodesApi, 'search_shows', side_effect=MyEpisodesError('slow down', status=429)
            ),
            mock.patch.object(MyEpisodesApi, 'mark_acquired') as mark_acquired,
        ):
            execute_task('unexpected_data')
        mark_acquired.assert_not_called()
        assert 'Not marking the remaining episodes' in caplog.text


# --- Online, against the test account ---


@pytest.mark.online
class TestMyEpisodesList:
    config = f"""
        tasks:
          followed:
            myepisodes_list:
              api_key: {API_KEY}
          all_stripped:
            myepisodes_list:
              api_key: {API_KEY}
              strip_dates: yes
              include_ignored: yes
          bad_key:
            myepisodes_list:
              api_key: {BAD_KEY}
    """

    def test_followed(self, execute_task):
        task = execute_task('followed')
        assert sorted(e['title'] for e in task.entries) == [
            'Dark Matter (2024)',
            'Firefly',
            'The Office (US)',
            'The Simpsons',
        ]
        entry = task.find_entry(title='The Simpsons')
        assert entry['series_name'] == 'The Simpsons'
        assert entry['myepisodes_id'] == 10
        assert entry['myepisodes_status'] == 'Running'
        assert entry['url'] == 'https://www.myepisodes.com/epsbyshow/10'

    def test_pagination(self, execute_task, use_vcr, monkeypatch):
        monkeypatch.setattr('flexget.components.myepisodes.api_myepisodes.MY_SHOWS_PAGE_SIZE', 3)
        task = execute_task('followed')
        assert len(task.entries) == 4
        offsets = [dict(r.query)['offset'] for r in requests_to(use_vcr, 'GET', '/me/shows')]
        assert offsets == ['0', '3']

    def test_strip_dates_and_ignored(self, execute_task):
        task = execute_task('all_stripped')
        assert task.find_entry(title='Dark Matter')['myepisodes_id'] == 27584
        assert task.find_entry(title='Battlestar Galactica')['myepisodes_id'] == 463
        assert task.find_entry(title='The Office (US)')

    def test_bad_key(self, execute_task):
        execute_task('bad_key', abort=True)


@pytest.mark.online
class TestMyEpisodesOutput:
    config = f"""
        templates:
          global:
            accept_all: yes
            myepisodes:
              api_key: {API_KEY}
        tasks:
          followed:
            mock:
              - {{title: 'The.Simpsons.S01E02', series_name: 'The Simpsons', series_season: 1, series_episode: 2}}
          user_id:
            mock:
              - {{title: 'Wrong.Name.S01E01', series_name: 'Wrong Name', series_season: 1, series_episode: 1, myepisodes_id: 112}}
          tvmaze_id:
            mock:
              - {{title: 'The.Office.S01E01', series_name: 'The Office', series_season: 1, series_episode: 1, tvmaze_series_id: 526}}
          identical_names:
            mock:
              - {{title: 'Doctor.Who.S01E01', series_name: 'Doctor Who', series_season: 1, series_episode: 1}}
          unmatched:
            mock:
              - {{title: 'Battlestar.Galactica.S01E01', series_name: 'Battlestar Galactica', series_season: 1, series_episode: 1}}
              - {{title: 'Battlestar.Galactica.S01E02', series_name: 'Battlestar Galactica', series_season: 1, series_episode: 2}}
              - {{title: 'Aoeu.Htns.S01E01', series_name: 'Aoeu Htns', series_season: 1, series_episode: 1}}
              - {{title: 'Aoeu.Htns.S01E02', series_name: 'Aoeu Htns', series_season: 1, series_episode: 2}}
          missing_episode:
            mock:
              - {{title: 'The.Simpsons.S99E99', series_name: 'The Simpsons', series_season: 99, series_episode: 99}}
              - {{title: 'The.Simpsons.S01E03', series_name: 'The Simpsons', series_season: 1, series_episode: 3}}
          bad_key:
            mock:
              - {{title: 'Firefly.S01E01', series_name: 'Firefly', series_season: 1, series_episode: 1, myepisodes_id: 112}}
              - {{title: 'Firefly.S01E02', series_name: 'Firefly', series_season: 1, series_episode: 2}}
            myepisodes:
              api_key: {BAD_KEY}
    """

    def test_followed_show(self, execute_task, use_vcr):
        task = execute_task('followed')
        assert task.find_entry('accepted')['myepisodes_id'] == 10
        assert marked(use_vcr) == ['/me/episodes/10/1/2']
        assert not searched(use_vcr)
        # The match is remembered
        with Session() as session:
            assert session.query(MyEpisodesInfo).one().myepisodes_id == 10

    def test_user_set_id_wins(self, execute_task, use_vcr):
        """A myepisodes_id on the entry is used as is, even if the name doesn't match."""
        execute_task('user_id')
        assert marked(use_vcr) == ['/me/episodes/112/1/1']
        assert not requests_to(use_vcr, 'GET', '/')

    def test_search_by_tvmaze_id(self, execute_task, use_vcr):
        """Another show is named exactly `The Office`; the TVMaze id picks the US one."""
        execute_task('tvmaze_id')
        assert searched(use_vcr) == ['The Office']
        assert marked(use_vcr) == ['/me/episodes/834/1/1']

    def test_identical_names_are_not_guessed(self, execute_task, use_vcr, caplog):
        """MyEpisodes lists two shows named exactly `Doctor Who`."""
        execute_task('identical_names')
        assert not marked(use_vcr)
        assert 'Doctor Who (114)' in caplog.text
        assert 'Doctor Who (29256)' in caplog.text

    def test_unmatched_shows_searched_and_warned_once(self, execute_task, use_vcr, caplog):
        execute_task('unmatched')
        assert not marked(use_vcr)
        assert searched(use_vcr) == ['Battlestar Galactica', 'Aoeu Htns']
        warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
        assert sum('(myepisodes id 59) is not in your' in m for m in warnings) == 1
        assert sum('No show named `Aoeu Htns`' in m for m in warnings) == 1

    def test_test_mode_only_reads(self, execute_task, use_vcr, caplog):
        execute_task('followed', options={'test': True})
        assert not requests_to(use_vcr, 'PUT', '/')
        assert 'Would mark S01E02' in caplog.text

    def test_missing_episode_continues(self, execute_task, use_vcr, caplog):
        execute_task('missing_episode')
        assert marked(use_vcr) == ['/me/episodes/10/99/99', '/me/episodes/10/1/3']
        assert 'Could not mark `The.Simpsons.S99E99` as acquired' in caplog.text

    def test_bad_key_stops(self, execute_task, use_vcr, caplog):
        execute_task('bad_key')
        assert len(use_vcr.requests) == 1
        assert 'MyEpisodes refused the API key' in caplog.text
