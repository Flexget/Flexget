"""Tests for the MyEpisodes plugins.

These tests never go online. The HTTP transport of the API client is replaced by
:class:`FakeMyEpisodes`, which serves made-up data. Do not add recorded cassettes here.
"""

import json
from types import SimpleNamespace

import pytest
import yaml
from loguru import logger

from flexget import config_schema
from flexget.components.myepisodes import api_myepisodes as me_api
from flexget.components.myepisodes.api_myepisodes import (
    API_KEY_MESSAGE,
    MyEpisodesApi,
    MyEpisodesError,
)
from flexget.components.myepisodes.db import MyEpisodesInfo
from flexget.components.myepisodes.myepisodes import (
    MyEpisodes,
    match_by_name,
    same_name,
    select_show,
)
from flexget.components.myepisodes.myepisodes_list import MyEpisodesList
from flexget.entry import Entry, register_lazy_lookup
from flexget.manager import Session
from flexget.utils import requests
from flexget.utils.requests import RequestException

API_KEY = 'myeps_test_dummy'

FOLLOWED = [
    {
        'showid': 101,
        'showname': 'Foo Show',
        'url': '/Foo_Show',
        'status': {'id': 1, 'name': 'Running'},
        'episodes': 10,
        'ignored': False,
    },
    {
        'showid': 102,
        'showname': 'Bar Show (2005)',
        'url': '/Bar_Show_2005',
        'status': {'id': 2, 'name': 'Ended'},
        'episodes': 20,
        'ignored': False,
    },
]
DISMISSED = [
    {
        'showid': 103,
        'showname': 'Baz Show',
        'url': '',
        'status': 'Ended',
        'episodes': 5,
        'ignored': True,
    }
]
CATALOGUE = [
    {'showid': 201, 'showname': 'Qux Show', 'external': {'tvmaze': 9001, 'thetvdb': 7001}},
    {'showid': 202, 'showname': 'Qux Show', 'external': {'tvmaze': 9002, 'thetvdb': 7002}},
    {'showid': 203, 'showname': 'Quux', 'external': {'tvmaze': None, 'thetvdb': None}},
    {'showid': 204, 'showname': 'Quux: The Return', 'external': None},
    {'showid': 105, 'showname': 'Followed Elsewhere', 'external': {'tvmaze': 9005}},
]


def applied_authorization(auth):
    """Return the Authorization header that a requests auth object adds to a request."""
    if auth is None:
        return None
    request = SimpleNamespace(headers={})
    auth(request)
    return request.headers.get('Authorization')


class FakeResponse:
    """Mimics :class:`requests.Response`. A ``str`` body is sent as raw, non-JSON text."""

    def __init__(self, status_code=200, body=None, headers=None):
        self.status_code = status_code
        if body is None:
            self.content = b''
        elif isinstance(body, str):
            self.content = body.encode()
        else:
            self.content = json.dumps(body).encode()
        self.headers = headers or {}

    def json(self):
        # Like requests, raises a ValueError (JSONDecodeError) when the body is not JSON
        return json.loads(self.content)


class FakeMyEpisodes:
    """Stand-in for the MyEpisodes API, plugged into :meth:`MyEpisodesApi._send`."""

    def __init__(self):
        self.calls = []
        self.followed = list(FOLLOWED)
        self.dismissed = list(DISMISSED)
        self.catalogue = list(CATALOGUE)
        self.page_size = None
        # (method, path prefix) -> list of FakeResponse, served before the normal behaviour
        self.overrides = {}

    def send(self, method, url, params=None, json=None, headers=None, auth=None):
        path = url.removeprefix(me_api.API_URL)
        self.calls.append({
            'method': method,
            'path': path,
            'params': params,
            'json': json,
            'headers': headers,
            'authorization': applied_authorization(auth),
        })
        for (o_method, prefix), responses in self.overrides.items():
            if o_method == method and path.startswith(prefix) and responses:
                response = responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response

        if method == 'GET' and path == '/me/shows':
            shows = {
                '0': self.followed,
                '1': self.dismissed,
                'all': self.followed + self.dismissed,
            }[params['ignored']]
            limit = self.page_size or params['limit']
            offset = params['offset']
            page = shows[offset : offset + limit]
            return FakeResponse(
                body={
                    'data': page,
                    'meta': {
                        'limit': limit,
                        'offset': offset,
                        'has_more': offset + limit < len(shows),
                    },
                }
            )
        if method == 'GET' and path == '/shows':
            term = params['search'].casefold()
            found = [s for s in self.catalogue if term in s['showname'].casefold()]
            return FakeResponse(body={'data': found, 'meta': {'has_more': False}})
        if method == 'PUT' and path.startswith('/me/episodes/'):
            return FakeResponse(body={'ok': True})
        return FakeResponse(404, {'error': {'code': 'not_found', 'message': 'Not found'}})

    def calls_to(self, method, prefix=''):
        return [c for c in self.calls if c['method'] == method and c['path'].startswith(prefix)]

    @property
    def marked(self):
        return [c['path'] for c in self.calls_to('PUT', '/me/episodes/')]


@pytest.fixture
def fake_api(monkeypatch):
    fake = FakeMyEpisodes()
    monkeypatch.setattr(
        MyEpisodesApi, '_send', lambda self, method, url, **kw: fake.send(method, url, **kw)
    )
    monkeypatch.setattr(
        me_api.time, 'sleep', lambda seconds: fake.calls.append({'sleep': seconds})
    )
    return fake


LAZY_ID_CALLS = []


@register_lazy_lookup('myepisodes_test_lazy_ids')
def lazy_ids(entry):
    LAZY_ID_CALLS.append(entry['title'])
    entry['tvdb_id'] = 7001
    entry['tvmaze_series_id'] = 9001


def series_entry(series_name, **fields):
    return Entry(title=f'{series_name} S01E01', url='mock://x', series_name=series_name, **fields)


def schema_errors(schema, config):
    return [e.message for e in config_schema.process_config(config, schema)]


class TestSchema:
    @pytest.mark.parametrize('plugin_class', [MyEpisodes, MyEpisodesList])
    def test_api_key_valid(self, plugin_class):
        assert not schema_errors(plugin_class.schema, {'api_key': API_KEY})

    @pytest.mark.parametrize('plugin_class', [MyEpisodes, MyEpisodesList])
    def test_username_password_rejected(self, plugin_class):
        errors = schema_errors(plugin_class.schema, {'username': 'someone', 'password': 'secret'})
        assert errors
        assert all(e == API_KEY_MESSAGE for e in errors)

    @pytest.mark.parametrize('plugin_class', [MyEpisodes, MyEpisodesList])
    def test_other_unknown_key(self, plugin_class):
        errors = schema_errors(plugin_class.schema, {'api_key': API_KEY, 'nope': 1})
        assert errors == ['The key `nope` is not valid here.']

    def test_list_defaults(self):
        config = {'api_key': API_KEY}
        config_schema.process_config(config, MyEpisodesList.schema)
        assert config == {'api_key': API_KEY, 'strip_dates': False, 'include_ignored': False}


class TestHelpers:
    def test_same_name_ignores_only_case_and_spaces(self):
        assert same_name('Night  Watch (2019)', 'night watch (2019)')
        assert not same_name('Night Watch 2019', 'Night Watch (2019)')
        assert not same_name("Grey's Show", 'Greys Show')
        assert same_name(None, '')

    def test_match_by_name_needs_a_single_show(self):
        shows = [{'showid': 1, 'showname': 'Twin'}, {'showid': 2, 'showname': 'Twin'}]
        assert match_by_name(series_entry('Twin'), shows) is None
        assert match_by_name(series_entry('Twin'), shows[:1]) == 1

    def test_select_by_tvmaze_id(self):
        assert select_show(series_entry('Qux Show', tvmaze_series_id=9002), CATALOGUE) == 202

    def test_select_by_tvdb_id(self):
        assert select_show(series_entry('Qux Show', tvdb_id=7001), CATALOGUE) == 201

    def test_select_by_exact_name(self):
        assert select_show(series_entry('quux'), CATALOGUE) == 203

    def test_select_ambiguous(self):
        assert select_show(series_entry('Qux Show'), CATALOGUE) is None

    def test_select_unknown_external_id_falls_back_to_name(self):
        assert select_show(series_entry('Quux', tvmaze_series_id=1), CATALOGUE) == 203

    def test_select_nothing(self):
        assert select_show(series_entry('Nothing'), []) is None

    def test_lazy_ids_are_not_looked_up(self):
        """Ids from a lookup that hasn't run yet are ignored, and the lookup isn't forced."""
        LAZY_ID_CALLS.clear()
        entry = series_entry('Qux Show')
        entry.add_lazy_fields(lazy_ids, ['tvdb_id', 'tvmaze_series_id'])
        assert select_show(entry, CATALOGUE) is None
        assert LAZY_ID_CALLS == []

    def test_db_repr(self):
        assert repr(MyEpisodesInfo('foo show', 101)) == (
            '<MyEpisodesInfo(series_name=foo show, myepisodes_id=101)>'
        )


class TestApi:
    def test_auth_header_and_pagination(self, fake_api):
        fake_api.page_size = 1
        shows = list(MyEpisodesApi(API_KEY).iter_my_shows())
        assert [s['showid'] for s in shows] == [101, 102]
        gets = fake_api.calls_to('GET', '/me/shows')
        assert [c['params']['offset'] for c in gets] == [0, 1]
        for call in gets:
            assert call['authorization'] == f'Bearer {API_KEY}'
            assert 'Authorization' not in call['headers']
            assert API_KEY not in json.dumps(call['params'])

    def test_rate_limit_retries_once(self, fake_api):
        fake_api.overrides[('GET', '/shows')] = [
            FakeResponse(429, {'error': {'code': 'rate_limited'}}, {'Retry-After': '2'})
        ]
        assert [s['showid'] for s in MyEpisodesApi(API_KEY).search_shows('Quux')] == [203, 204]
        assert {'sleep': 2.0} in fake_api.calls

    def test_rate_limit_gives_up(self, fake_api):
        fake_api.overrides[('GET', '/shows')] = [
            FakeResponse(429, None, {'Retry-After': 'soon'}),
            FakeResponse(429, {'error': {'code': 'rate_limited', 'message': 'Slow down'}}),
        ]
        with pytest.raises(MyEpisodesError, match='Slow down') as exc:
            MyEpisodesApi(API_KEY).search_shows('Quux')
        assert exc.value.status == 429
        assert exc.value.code == 'rate_limited'
        assert {'sleep': 1.0} in fake_api.calls

    def test_auth_error(self, fake_api):
        fake_api.overrides[('GET', '/me/shows')] = [
            FakeResponse(401, {'error': {'code': 'invalid_token', 'message': 'Bad key'}})
        ]
        with pytest.raises(MyEpisodesError) as exc:
            list(MyEpisodesApi(API_KEY).iter_my_shows())
        assert exc.value.is_auth_error
        assert 'api-keys' in str(exc.value)

    def test_non_json_error(self, fake_api):
        fake_api.overrides[('GET', '/shows')] = [FakeResponse(500, 'oops')]
        with pytest.raises(MyEpisodesError, match='HTTP 500'):
            MyEpisodesApi(API_KEY).search_shows('Quux')

    def test_network_error(self, fake_api):
        fake_api.overrides[('GET', '/shows')] = [RequestException('boom')]
        with pytest.raises(MyEpisodesError, match='boom'):
            MyEpisodesApi(API_KEY).search_shows('Quux')

    def test_mark_acquired(self, fake_api):
        MyEpisodesApi(API_KEY).mark_acquired(101, '01', 2)
        (call,) = fake_api.calls_to('PUT')
        assert call['path'] == '/me/episodes/101/1/2'
        assert call['json'] == {'acquired': True}

    def test_session_transport(self):
        """Without the fake, requests go through the given session, throttled and unraised."""

        class RecordingSession:
            def __init__(self):
                self.limiters = []
                self.requests = []

            def add_domain_limiter(self, limiter, replace=True):
                self.limiters.append((limiter.domain, replace))

            def request(self, method, url, **kwargs):
                self.requests.append((method, url, kwargs))
                return FakeResponse(body={'data': [], 'meta': {'has_more': False}})

        session = RecordingSession()
        assert MyEpisodesApi(API_KEY, session=session).search_shows('Quux') == []
        assert session.limiters == [('api.myepisodes.com', False)]
        ((method, url, kwargs),) = session.requests
        assert (method, url) == ('GET', 'https://api.myepisodes.com/v1/shows')
        assert kwargs['raise_status'] is False
        assert applied_authorization(kwargs['auth']) == f'Bearer {API_KEY}'
        assert API_KEY not in repr(kwargs)
        assert kwargs['params'] == {'search': 'Quux'}


class TestKeyNotLogged:
    def test_key_not_in_debug_log(self):
        """FlexGet logs every request's arguments at debug level; the key must not be there."""
        messages = []
        handler_id = logger.add(messages.append, level='DEBUG', format='{message}')
        try:
            # The test suite blocks the network, so the request itself fails after it is logged
            with pytest.raises(Exception, match='Online tests should use'):
                MyEpisodesApi(API_KEY, session=requests.Session()).search_shows('Quux')
        finally:
            logger.remove(handler_id)
        logged = ''.join(messages)
        assert 'api.myepisodes.com' in logged
        assert 'api key hidden' in logged
        assert API_KEY not in logged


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
          empty:
            myepisodes_list:
              api_key: {API_KEY}
          bad_key:
            myepisodes_list:
              api_key: {API_KEY}
    """

    def test_followed(self, execute_task, fake_api):
        fake_api.page_size = 1
        task = execute_task('followed')
        assert len(task.entries) == 2
        entry = task.find_entry(title='Foo Show')
        assert entry['series_name'] == 'Foo Show'
        assert entry['myepisodes_id'] == 101
        assert entry['myepisodes_status'] == 'Running'
        assert entry['url'] == 'https://www.myepisodes.com/epsbyshow/101'
        assert task.find_entry(title='Bar Show (2005)')
        assert fake_api.calls_to('GET', '/me/shows')[0]['params']['ignored'] == '0'

    def test_strip_dates_and_ignored(self, execute_task, fake_api):
        task = execute_task('all_stripped')
        assert len(task.entries) == 3
        assert task.find_entry(title='Bar Show')['series_name'] == 'Bar Show'
        baz = task.find_entry(title='Baz Show')
        assert baz['url'] == 'https://www.myepisodes.com/epsbyshow/103'
        assert baz['myepisodes_status'] == 'Ended'
        assert fake_api.calls_to('GET', '/me/shows')[0]['params']['ignored'] == 'all'

    def test_empty(self, execute_task, fake_api):
        fake_api.followed = []
        task = execute_task('empty')
        assert len(task.all_entries) == 0

    def test_strip_dates_keeps_bare_year(self, execute_task, fake_api):
        fake_api.followed = [{'showid': 105, 'showname': 'Orbit: 1999', 'status': None}]
        task = execute_task('all_stripped')
        assert [e['title'] for e in task.all_entries] == ['Orbit: 1999', 'Baz Show']

    def test_invalid_entry_skipped(self, execute_task, fake_api):
        fake_api.followed = [
            {'showid': 104, 'showname': '', 'url': '/x', 'status': None},
            {'showname': 'No Id'},
            *FOLLOWED,
        ]
        task = execute_task('empty')
        assert sorted(e['myepisodes_id'] for e in task.all_entries) == [101, 102]

    def test_bad_key(self, execute_task, fake_api):
        fake_api.overrides[('GET', '/me/shows')] = [
            FakeResponse(401, {'error': {'code': 'invalid_token', 'message': 'Bad key'}})
        ]
        execute_task('bad_key', abort=True)


class TestMyEpisodesOutput:
    config = """
        templates:
          global:
            accept_all: yes
            myepisodes:
              api_key: myeps_test_dummy
        tasks:
          user_id:
            mock:
              - {title: 'Wrong.Name.S01E02', series_name: 'Wrong Name', series_season: 1, series_episode: 2, myepisodes_id: '999'}
          bad_user_id:
            mock:
              - {title: 'Foo.Show.S01E02', series_name: 'Foo Show', series_season: 1, series_episode: 2, myepisodes_id: 'abc'}
          followed:
            mock:
              - {title: 'foo.show.s01e02', series_name: 'foo show', series_season: 1, series_episode: 2}
          followed_alt_name:
            mock:
              - {title: 'Bar.S02E03', series_name: 'Bar', tvmaze_series_name: 'Bar Show (2005)', series_season: 2, series_episode: 3}
          search_external:
            mock:
              - {title: 'Qux.Show.S01E01', series_name: 'Qux Show', tvmaze_series_id: 9002, series_season: 1, series_episode: 1}
          search_name:
            mock:
              - {title: 'Quux.S03E04', series_name: 'Quux', series_season: 3, series_episode: 4}
          search_followed_elsewhere:
            mock:
              - {title: 'Followed.Elsewhere.S01E01', series_name: 'Followed Elsewhere', series_season: 1, series_episode: 1}
          ambiguous:
            mock:
              - {title: 'Qux.Show.S01E01', series_name: 'Qux Show', series_season: 1, series_episode: 1}
          not_found:
            mock:
              - {title: 'Nothing.S01E01', series_name: 'Nothing', series_season: 1, series_episode: 1}
          missing_fields:
            mock:
              - {title: 'Foo.Show.S01E01', series_name: 'Foo Show'}
          many:
            mock:
              - {title: 'Foo.Show.S01E01', series_name: 'Foo Show', series_season: 1, series_episode: 1}
              - {title: 'Foo.Show.S01E02', series_name: 'Foo Show', series_season: 1, series_episode: 2}
          nothing_accepted:
            accept_all: no
            mock:
              - {title: 'Foo.Show.S01E01', series_name: 'Foo Show', series_season: 1, series_episode: 1}
    """

    def test_user_set_id_wins(self, execute_task, fake_api):
        """A configured myepisodes_id is used as is, even if the name doesn't match."""
        task = execute_task('user_id')
        assert fake_api.marked == ['/me/episodes/999/1/2']
        assert task.find_entry('accepted')['myepisodes_id'] == 999
        assert not fake_api.calls_to('GET')
        with Session() as session:
            assert not session.query(MyEpisodesInfo).count()

    def test_user_set_invalid_id(self, execute_task, fake_api):
        execute_task('bad_user_id')
        assert not fake_api.calls

    def test_followed_show(self, execute_task, fake_api):
        execute_task('followed')
        assert fake_api.marked == ['/me/episodes/101/1/2']
        assert not fake_api.calls_to('GET', '/shows')
        with Session() as session:
            info = session.query(MyEpisodesInfo).one()
            assert (info.series_name, info.myepisodes_id) == ('foo show', 101)

    def test_db_cache_used(self, execute_task, fake_api):
        with Session() as session:
            session.add(MyEpisodesInfo('foo show', 555))
        execute_task('followed')
        assert fake_api.marked == ['/me/episodes/555/1/2']
        assert not fake_api.calls_to('GET')

    def test_cache_renamed(self, execute_task, fake_api):
        with Session() as session:
            session.add(MyEpisodesInfo('old name', 101))
        execute_task('followed')
        with Session() as session:
            info = session.query(MyEpisodesInfo).one()
            assert (info.series_name, info.myepisodes_id) == ('foo show', 101)

    def test_lookup_names_are_ignored(self, execute_task, fake_api):
        """Only series_name is matched, not names set by lookup plugins."""
        execute_task('followed_alt_name')
        assert [c['params']['search'] for c in fake_api.calls_to('GET', '/shows')] == ['Bar']
        assert not fake_api.marked

    def test_search_by_external_id(self, execute_task, fake_api):
        fake_api.followed.append({'showid': 202, 'showname': 'Something Else', 'ignored': False})
        execute_task('search_external')
        assert fake_api.marked == ['/me/episodes/202/1/1']

    def test_search_by_name_unfollowed_is_skipped(self, execute_task, fake_api):
        execute_task('search_name')
        assert fake_api.calls_to('GET', '/shows')
        assert not fake_api.marked
        with Session() as session:
            assert not session.query(MyEpisodesInfo).count()

    def test_search_by_name_followed(self, execute_task, fake_api):
        fake_api.dismissed.append({'showid': 203, 'showname': 'Quux (renamed)', 'ignored': True})
        execute_task('search_name')
        assert fake_api.marked == ['/me/episodes/203/3/4']

    def test_search_followed_elsewhere(self, execute_task, fake_api):
        fake_api.followed.append({'showid': 105, 'showname': 'Other Name', 'ignored': False})
        execute_task('search_followed_elsewhere')
        assert fake_api.marked == ['/me/episodes/105/1/1']

    def test_ambiguous(self, execute_task, fake_api, caplog):
        execute_task('ambiguous')
        assert not fake_api.marked
        assert 'Qux Show (201)' in caplog.text
        assert 'Qux Show (202)' in caplog.text

    def test_not_found(self, execute_task, fake_api, caplog):
        # A search result without a show id is ignored
        fake_api.catalogue.append({'showname': 'Nothing'})
        execute_task('not_found')
        assert not fake_api.marked
        assert 'No show named `Nothing`' in caplog.text

    def test_missing_fields(self, execute_task, fake_api):
        execute_task('missing_fields')
        assert not fake_api.calls

    def test_test_mode(self, execute_task, fake_api, caplog):
        execute_task('followed', options={'test': True})
        assert not fake_api.marked
        assert 'Would mark S01E02' in caplog.text

    def test_nothing_accepted(self, execute_task, fake_api):
        execute_task('nothing_accepted')
        assert not fake_api.calls

    def test_auth_error_stops(self, execute_task, fake_api):
        fake_api.overrides[('PUT', '/me/episodes/')] = [
            FakeResponse(403, {'error': {'code': 'insufficient_scope', 'message': 'No write'}})
        ]
        execute_task('many')
        assert len(fake_api.calls_to('PUT')) == 1

    def test_entry_error_continues(self, execute_task, fake_api):
        fake_api.overrides[('PUT', '/me/episodes/')] = [
            FakeResponse(404, {'error': {'code': 'not_found', 'message': 'No such episode'}})
        ]
        execute_task('many')
        assert len(fake_api.calls_to('PUT')) == 2
        assert fake_api.marked[-1] == '/me/episodes/101/1/2'


# Made-up shows with several versions: a reboot with a year, countries, and three versions
# that MyEpisodes lists under the very same name
VERSIONED_SHOWS = [
    {'showid': 401, 'showname': 'Night Watch', 'external': {'tvmaze': 9401}},
    {'showid': 402, 'showname': 'Night Watch (2019)', 'external': {'tvmaze': 9402}},
    {'showid': 601, 'showname': 'Bounty (US)', 'external': {'tvmaze': 9601}},
    {'showid': 602, 'showname': 'Bounty (UK)', 'external': {'tvmaze': 9602}},
    {'showid': 501, 'showname': 'The Gauntlet', 'external': {'tvmaze': 9501, 'thetvdb': 7501}},
    {'showid': 502, 'showname': 'The Gauntlet', 'external': {'tvmaze': 9502, 'thetvdb': 7502}},
    {'showid': 503, 'showname': 'The Gauntlet', 'external': {'tvmaze': 9503, 'thetvdb': 7503}},
]


def mark_entry(execute_task, **fields):
    """Run the myepisodes output on one accepted S01E01 entry with these fields."""
    entry = {'title': 'Some.Show.S01E01', 'series_season': 1, 'series_episode': 1, **fields}
    task = {'mock': [entry], 'accept_all': True, 'myepisodes': {'api_key': API_KEY}}
    return execute_task('mark', config=yaml.safe_dump(task))


class TestNaming:
    """Names must be spelled as on MyEpisodes; otherwise myepisodes_id decides."""

    @pytest.fixture
    def versions(self, fake_api):
        fake_api.catalogue = list(VERSIONED_SHOWS)
        fake_api.followed = [dict(s, ignored=False) for s in VERSIONED_SHOWS]
        return fake_api

    @pytest.mark.parametrize(
        ('series_name', 'showid'),
        [
            ('Night Watch', 401),
            ('night  watch (2019)', 402),
            ('Bounty (US)', 601),
            ('Bounty (UK)', 602),
        ],
    )
    def test_exact_name(self, execute_task, versions, series_name, showid):
        mark_entry(execute_task, series_name=series_name)
        assert versions.marked == [f'/me/episodes/{showid}/1/1']
        assert not versions.calls_to('GET', '/shows')

    @pytest.mark.parametrize('series_name', ['Night Watch 2019', 'Bounty US', 'Bounty'])
    def test_other_spelling_is_not_guessed(self, execute_task, versions, series_name):
        mark_entry(execute_task, series_name=series_name)
        assert not versions.marked

    def test_identical_names_are_not_guessed(self, execute_task, versions, caplog):
        mark_entry(execute_task, series_name='The Gauntlet')
        assert not versions.marked
        for showid in (501, 502, 503):
            assert f'The Gauntlet ({showid})' in caplog.text

    def test_identical_names_resolved_by_myepisodes_id(self, execute_task, versions):
        mark_entry(execute_task, series_name='The Gauntlet', myepisodes_id=502)
        assert versions.marked == ['/me/episodes/502/1/1']
        assert not versions.calls_to('GET')

    @pytest.mark.parametrize(
        ('ids', 'showid'), [({'tvdb_id': 7503}, 503), ({'tvmaze_series_id': 9501}, 501)]
    )
    def test_identical_names_resolved_by_id_on_entry(self, execute_task, versions, ids, showid):
        mark_entry(execute_task, series_name='The Gauntlet', **ids)
        assert versions.marked == [f'/me/episodes/{showid}/1/1']

    def test_search_uses_name_as_written(self, execute_task, fake_api):
        fake_api.catalogue = list(VERSIONED_SHOWS)
        fake_api.followed = [{'showid': 402, 'showname': 'Other', 'ignored': False}]
        mark_entry(execute_task, series_name='Night Watch (2019)')
        assert [c['params']['search'] for c in fake_api.calls_to('GET', '/shows')] == [
            'Night Watch (2019)'
        ]
        assert fake_api.marked == ['/me/episodes/402/1/1']
