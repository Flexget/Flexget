import pytest

from flexget.api.app import base_message
from flexget.components.managed_lists.lists.series_list.api import ObjectsContainer as OC
from flexget.utils import json


class TestSeriesListAPI:
    config = 'tasks: {}'

    @pytest.fixture
    def call(self, api_client, schema_match):
        """Make a request, verify status code and schema of the response and return the data."""

        def call(method, url, status, schema=base_message, payload=None):
            kwargs = {} if payload is None else {'data': json.dumps(payload)}
            rsp = getattr(api_client, method)(f'/series_list/{url}', **kwargs)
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

    def test_series(self, call, series_list):
        assert call('get', '1/series/', 200, OC.return_series) == []

        payload = {'series_name': 'Castle (2009)', 'series_identifiers': {'tvdb_id': 83462}}
        series = call('json_post', '1/series/', 201, OC.series_object, payload)
        assert (series['title'], series['year']) == ('Castle', 2009)
        assert series['series_identifiers'] == {'tvdb_id': 83462}
        assert call('get', '1/series/', 200, OC.return_series) == [series]
        assert call('get', '1/series/1/', 200, OC.series_object) == series

        # Already exists, by name and by identifier
        call('json_post', '1/series/', 409, payload={'series_name': 'castle', 'series_year': 2009})
        payload = {'series_name': 'other', 'series_identifiers': {'tvdb_id': '83462'}}
        call('json_post', '1/series/', 409, payload=payload)

        payload = {'series_name': 'other', 'series_identifiers': {'bla': 1}}
        call('json_post', '1/series/', 400, payload=payload)
        call('json_post', '1/series/', 422, schema=None, payload={'series_year': 2009})

        call('get', '10/series/', 404)
        call('json_post', '10/series/', 404, payload={'series_name': 'other'})

    def test_single_series(self, call, series_list):
        call('json_post', '', 201, OC.list_object, {'name': 'another'})
        payload = {'series_name': 'Castle', 'series_identifiers': {'tvdb_id': 83462}}
        call('json_post', '1/series/', 201, OC.series_object, payload)

        series = call('json_put', '1/series/1/', 200, OC.series_object, {'tvmaze_id': 7})
        assert series['series_identifiers'] == {'tvmaze_id': 7}
        assert call('get', '1/series/1/', 200, OC.series_object) == series
        call('json_put', '1/series/1/', 400, payload={'bla': 1})
        call('json_put', '1/series/10/', 404, payload={'tvmaze_id': 7})

        # Series is not accessible through another list
        call('get', '2/series/1/', 404)
        call('delete', '2/series/1/', 404)

        call('delete', '1/series/1/', 200)
        call('get', '1/series/1/', 404)
        call('delete', '1/series/1/', 404)

    def test_pagination(self, call, series_list):
        for name in ('b', 'c', 'a'):
            call('json_post', '1/series/', 201, OC.series_object, {'series_name': name})

        rsp = call('get', '1/series/?order=asc&per_page=2', 200, schema=None)
        assert [s['title'] for s in json.loads(rsp.get_data(as_text=True))] == ['a', 'b']
        assert int(rsp.headers['Total-Count']) == 3
        assert int(rsp.headers['Count']) == 2

        data = call('get', '1/series/?order=asc&per_page=2&page=2', 200, OC.return_series)
        assert [s['title'] for s in data] == ['c']
        data = call('get', '1/series/?sort_by=id&order=desc', 200, OC.return_series)
        assert [s['title'] for s in data] == ['a', 'c', 'b']
        call('get', '1/series/?per_page=2&page=3', 404)

    def test_batch_remove(self, call, series_list):
        for name in ('a', 'b', 'c'):
            call('json_post', '1/series/', 201, OC.series_object, {'series_name': name})
        call('json_delete', '1/series/batch', 204, schema=None, payload={'ids': [1, 3]})
        data = call('get', '1/series/', 200, OC.return_series)
        assert [s['title'] for s in data] == ['b']
        call('json_delete', '10/series/batch', 404, payload={'ids': [2]})

    def test_identifiers(self, call):
        assert 'tvdb_id' in call('get', 'identifiers/', 200, OC.return_identifiers)
