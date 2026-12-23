from unittest import mock

import pytest

from flexget.api.app import base_message
from flexget.components.series.api import ObjectsContainer as SeriesOC
from flexget.components.series.db import Episode, EpisodeRelease
from flexget.components.series.series_list.api import ObjectsContainer as OC
from flexget.manager import Session
from flexget.task import TaskConfigHash
from flexget.utils import json, requests


class TestSeriesListAPI:
    config = 'tasks: {}'

    @pytest.fixture
    def call(self, api_client, schema_match):
        """Make a request, verify status code and schema of the response and return the data."""

        def call(method, url, status, schema=base_message, payload=None):
            kwargs = {} if payload is None else {'data': json.dumps(payload)}
            rsp = getattr(api_client, method)(
                url if url.startswith('/') else f'/series_list/{url}', **kwargs
            )
            assert rsp.status_code == status, rsp.get_data(as_text=True)
            if schema is None:
                return rsp
            data = json.loads(rsp.get_data(as_text=True))
            assert not schema_match(schema, data)
            return data

        return call

    @pytest.fixture
    def series_list(self, call):
        return call('json_post', '', 201, OC.list_object, {'name': 'test'})

    def test_lists(self, call):
        assert call('get', '', 200, OC.return_lists) == []

        created = call('json_post', '', 201, OC.list_object, {'name': 'test'})
        assert created['name'] == 'test'
        assert call('get', '', 200, OC.return_lists) == [created]
        assert call('get', '?name=es', 200, OC.return_lists) == [created]
        assert call('get', '?name=foo', 200, OC.return_lists) == []
        assert call('get', '1/', 200, OC.list_object) == created

        call('json_post', '', 409, payload={'name': 'test'})
        call('json_post', '', 422, schema=None, payload={})

        call('delete', '1/', 200)
        call('get', '1/', 404)
        call('delete', '1/', 404)

    @pytest.fixture
    def add(self, call, series_list):
        def add(name, status=201, list_id=1, **payload):
            schema = SeriesOC.single_series_object if status == 201 else OC.conflict_object
            payload = {'series_name': name, **payload} if name else payload
            return call('json_post', f'{list_id}/series/', status, schema, payload)

        return add

    @pytest.fixture
    def names(self, call):
        def names(query):
            shows = call('get', f'/series/?{query}', 200, SeriesOC.series_list_schema)
            return [show['name'] for show in shows]

        return names

    def test_add_and_remove(self, call, add, names):
        series = add(
            'Castle', series_year=2009, series_identifiers={'tvdb_id': 83462}, begin='s02'
        )
        assert series['name'] == 'Castle (2009)'
        assert series['identifiers'] == {'tvdb_id': 83462}
        assert series['lists'] == [{'id': 1, 'name': 'test'}]
        assert series['begin_episode']['identifier'] == 'S02E01'
        assert call('get', '/series/1/', 200, SeriesOC.single_series_object) == series

        # Already on the list, by name and by identifier
        assert 'similar' not in add('castle 2009', 409)
        add('other', 409, series_identifiers={'tvdb_id': '83462'})

        add('other', 400, series_identifiers={'bla': 1})
        add('other', 404, list_id=10)
        add(None, 404, series_id=10)
        for payload in ({'series_year': 1}, {'series_name': 'a', 'begin': 'bla'}):
            call('json_post', '1/series/', 422, schema=None, payload=payload)
        # None of the failures have left anything behind
        assert names('in_config=all') == ['Castle (2009)']

        call('delete', '1/series/1/', 200)
        call('delete', '1/series/1/', 404)
        assert names('in_config=active') == []
        assert names('in_config=all') == ['Castle (2009)']

    def test_similar(self, call, add):
        call('json_post', '', 201, OC.list_object, {'name': 'other'})
        add('Castle')
        similar = [{'id': 1, 'name': 'Castle'}]
        assert add('Castle', 409, series_year=2009, list_id=2)['similar'] == similar
        # It was the same series
        assert len(add(None, series_id=1, list_id=2)['lists']) == 2
        # It was a different one
        assert add('Castle', series_year=2009, allow_similar=True)['id'] == 2

        add('Dark (2017)')
        assert add('Dark', 409)['similar'] == [{'id': 3, 'name': 'Dark (2017)'}]
        add('Dark Matter')

    def test_get_series(self, call, add, names):
        call('json_post', '', 201, OC.list_object, {'name': 'other'})
        for name in ('b', 'c', 'a'):
            add(name)
        add('d', list_id=2)
        call('json_post', '/series/', 201, SeriesOC.single_series_object, {'name': 'e'})

        assert names('in_config=active&order=asc') == ['a', 'b', 'c', 'd']
        assert names('in_config=all&list_id=1&order=asc') == ['a', 'b', 'c']
        assert names('in_config=all&list_id=1&sort_by=added_to_list') == ['a', 'c', 'b']
        assert names('in_config=active&sort_by=added_to_list&per_page=2&page=2') == ['c', 'b']
        assert names('list_id=1') == []

    def test_edit(self, call, add):
        def edit(status=200, **payload):
            schema = SeriesOC.single_series_object if status == 200 else base_message
            return call('json_put', '/series/1/', status, schema, payload)

        add('a', series_identifiers={'tvdb_id': 1})
        assert edit(begin_episode='s04')['begin_episode']['identifier'] == 'S04E01'
        edit(begin_episode=None)
        show = call('get', '/series/1/', 200, schema=None)
        assert json.loads(show.get_data(as_text=True))['begin_episode'] is None
        assert edit(identifiers={'tvmaze_id': 7})['identifiers'] == {'tvdb_id': 1, 'tvmaze_id': 7}
        edit(400, identifiers={'bla': 7})

    def test_edit_begin_type(self, call, add):
        def edit(begin, status=200):
            schema = SeriesOC.single_series_object if status == 200 else base_message
            call('json_put', '/series/1/', status, schema, {'begin_episode': begin})

        # The first one was a mistake
        add('a', begin='7')
        edit('S04E01')
        edit('7')
        edit(None)
        edit('S04E01')
        with Session() as session:
            episode = session.query(Episode).first()
            episode.releases.append(EpisodeRelease())
        edit('7', 400)

    def test_begin_reprocesses_entries(self, call, add):
        def is_modified():
            with Session() as session:
                return not session.query(TaskConfigHash).count()

        def set_hash():
            with Session() as session:
                session.add(TaskConfigHash(task='test', hash='hash'))

        with mock.patch('flexget.manager.fire_event') as fire_event:
            set_hash()
            add('a')
            assert not is_modified()
            add('b', begin='S01')
            assert is_modified()
            set_hash()
            call('json_put', '/series/1/', 200, schema=None, payload={'begin_episode': 'S02'})
            assert is_modified()
        # It would restart the web server in the middle of the request
        assert not fire_event.called

    def test_batch_remove(self, call, add, names):
        for name in ('a', 'b', 'c'):
            add(name)
        call('json_delete', '1/series/batch', 204, schema=None, payload={'ids': [1, 3]})
        assert names('in_config=active') == ['b']
        call('json_delete', '10/series/batch', 404, payload={'ids': [2]})

    def test_identifiers(self, call):
        assert 'tvdb_id' in call('get', 'identifiers/', 200, OC.return_identifiers)

    @pytest.mark.online
    def test_lookup(self, call):
        results = call('get', 'lookup/?query=breaking b', 200, OC.lookup_results)
        assert results[0] == {
            'provider': 'trakt',
            'title': 'Breaking Bad',
            'year': 2008,
            'series_identifiers': {'trakt_show_id': 1388, 'tvdb_id': 81189},
        }

        # The result can be added to a list as is
        call('json_post', '', 201, OC.list_object, {'name': 'test'})
        payload = {
            'series_name': results[0]['title'],
            'series_year': results[0]['year'],
            'series_identifiers': results[0]['series_identifiers'],
        }
        call('json_post', '1/series/', 201, SeriesOC.single_series_object, payload)

        # Neither of the providers find anything
        assert call('get', 'lookup/?query=zzqqxxyy', 200, OC.lookup_results) == []

    @pytest.mark.online
    def test_lookup_fallback(self, call):
        with mock.patch(
            'flexget.components.series.series_list.lookup.get_session',
            side_effect=requests.RequestException('trakt is down'),
        ):
            results = call('get', 'lookup/?query=castle', 200, OC.lookup_results)
        assert results[0] == {
            'provider': 'tvmaze',
            'title': 'Castle',
            'year': 2009,
            'series_identifiers': {'tvmaze_id': 68, 'tvdb_id': 83462},
        }

    def test_lookup_errors(self, call):
        call('get', 'lookup/', 400, schema=None)
        call('get', 'lookup/?query=%20', 400)

        lookup = 'flexget.components.series.series_list.lookup'
        error = requests.RequestException('down')
        with (
            mock.patch(f'{lookup}.get_session', side_effect=error),
            mock.patch('flexget.components.tvmaze.api_tvmaze.requests.get', side_effect=error),
        ):
            call('get', 'lookup/?query=castle', 500)
