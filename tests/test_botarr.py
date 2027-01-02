import json
from unittest import mock

import pytest
from requests import RequestException, Response

URL = 'http://localhost:3001/api'
DOWNLOAD = ('POST', f'{URL}/download')
RESUME = ('POST', f'{URL}/transfers/t1/resume')
POLL = ('GET', f'{URL}/transfers/t1')


def response(data, status=200):
    resp = Response()
    resp.status_code = status
    resp._content = data if isinstance(data, bytes) else json.dumps(data).encode()
    return resp


def transfer(status, **kwargs):
    """Return a transfer as serialized by Botarr."""
    return response({
        'id': 't1',
        'url': {'network': 'Rizon', 'channel': '#channel', 'bot': 'Bot', 'slot': 1},
        'status': status,
        'file_name': 'Test.mkv',
        'size': 12345,
        'progress': 50.0,
        'error': None,
        'priority': 'high',
        **kwargs,
    })


class TestBotarr:
    config = """
        templates:
          global:
            accept_all: yes
            disable: [retry_failed]
            mock:
              - {title: 'Test.mkv', url: 'irc://Rizon/#channel/Bot/1'}
        tasks:
          submit:
            botarr:
              url: http://localhost:3001
              priority: high
          poll:
            botarr:
              url: http://localhost:3001
              poll_for_result: yes
              poll_timeout: 60
          invalid_url:
            template: no_global
            accept_all: yes
            disable: [retry_failed]
            mock:
              - {title: 'Invalid.mkv', url: 'http://example.com/file'}
            botarr:
              url: http://localhost:3001
    """

    @pytest.fixture
    def botarr(self, no_requests):
        """Fake Botarr API, maps requests to responses. Requests made are in `calls`."""

        class Api(dict):
            pass

        api = Api({
            DOWNLOAD: response({'transfer_id': 't1', 'status': 'paused'}),
            RESUME: response({'status': 'resumed', 'transfer_id': 't1'}),
        })
        api.calls = []

        def request(session, method, url, **kwargs):
            key = (method.upper(), url)
            api.calls.append((key, kwargs.get('json')))
            result = api[key]
            if isinstance(result, list):
                result = result.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with mock.patch('requests.Session.request', request):
            yield api

    @pytest.fixture
    def clock(self):
        """Make polling sleeps instant."""
        with mock.patch('flexget.plugins.output.botarr.time') as clock:
            clock.time.return_value = 0

            def sleep(seconds):
                clock.time.return_value += seconds

            clock.sleep.side_effect = sleep
            yield clock

    def test_submit_starts_download(self, botarr, execute_task):
        task = execute_task('submit')
        assert task.accepted[0]['botarr_transfer_id'] == 't1'
        assert botarr.calls == [
            (
                DOWNLOAD,
                {'url': 'irc://Rizon/#channel/Bot/1', 'priority': 'high', 'filename': 'Test.mkv'},
            ),
            (RESUME, None),
        ]

    def test_not_paused_is_not_resumed(self, botarr, execute_task):
        botarr[DOWNLOAD] = response({'transfer_id': 't1', 'status': 'pending'})
        assert execute_task('submit').accepted
        assert len(botarr.calls) == 1

    def test_resume_failure(self, botarr, execute_task):
        botarr[RESUME] = response({'error': 'Cannot resume transfer'}, 400)
        assert execute_task('submit').failed

    @pytest.mark.parametrize('option', ['test', 'learn'])
    def test_no_requests(self, botarr, execute_task, option):
        assert execute_task('submit', options={option: True}).accepted
        assert not botarr.calls

    def test_invalid_url(self, botarr, execute_task):
        assert execute_task('invalid_url').failed
        assert not botarr.calls

    @pytest.mark.parametrize(
        'error',
        [
            'Duplicate release: already active as Test.mkv',
            'Transfer already exists in history',
            'Transfer is already active',
        ],
    )
    def test_duplicate(self, botarr, execute_task, error):
        botarr[DOWNLOAD] = response({'error': error}, 400)
        task = execute_task('submit')
        assert task.accepted
        assert not task.failed

    @pytest.mark.parametrize(
        'result',
        [
            response({'error': 'Invalid URL'}, 400),
            response(b'Bad gateway', 502),
            response(b'<html>login</html>'),
            RequestException('Connection refused'),
        ],
    )
    def test_submit_error(self, botarr, execute_task, result):
        botarr[DOWNLOAD] = result
        assert execute_task('submit').failed

    def test_poll_completed(self, botarr, clock, execute_task):
        botarr[POLL] = [
            RequestException('temporary'),
            response(b'', 500),
            transfer('downloading'),
            transfer('completed'),
        ]
        entry = execute_task('poll').accepted[0]
        assert entry['botarr_status'] == 'completed'
        assert entry['botarr_filename'] == 'Test.mkv'
        assert entry['botarr_size'] == 12345

    @pytest.mark.parametrize('status', ['failed', 'cancelled'])
    def test_poll_failed(self, botarr, clock, execute_task, status):
        botarr[POLL] = transfer(status)
        assert execute_task('poll').failed[0]['botarr_status'] == status

    def test_poll_not_found(self, botarr, clock, execute_task):
        botarr[POLL] = response({'error': 'Transfer not found'}, 404)
        assert execute_task('poll').failed
        clock.sleep.assert_not_called()

    def test_poll_timeout(self, botarr, clock, execute_task):
        botarr[POLL] = transfer('downloading')
        assert execute_task('poll').accepted
        assert clock.sleep.call_count == 4
