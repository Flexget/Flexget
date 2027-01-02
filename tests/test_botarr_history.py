import json
from unittest import mock

import pytest
from requests import RequestException, Response

from flexget.plugins.input.botarr_history import BotarrHistory
from flexget.task import TaskAbort
from flexget.utils.simple_persistence import SimplePersistence


def transfer(id_, status='Completed', **kwargs):
    """Return a history item as serialized by Botarr."""
    return {
        'id': id_,
        'file_name': f'{id_}.mkv',
        'size': 1024,
        'network': 'irc.rizon.net',
        'bot': 'Bot1',
        'channel': '#channel1',
        'slot': 100,
        'priority': 'normal',
        'status': status,
        'error': None,
        'created_at': '2026-07-05T16:00:00+00:00',
        'completed_at': '2026-07-05T17:00:00+00:00',
        **kwargs,
    }


class TestBotarrHistory:
    config = """
        tasks:
          all:
            botarr_history:
              url: http://localhost:3001
              only_new: no
          completed:
            botarr_history:
              url: http://localhost:3001
              status: completed
              limit: 2
              only_new: no
          only_new:
            botarr_history:
              url: http://localhost:3001
    """

    @pytest.fixture
    def history(self, no_requests):
        """List of transfers in the faked Botarr instance, newest first."""
        # The in memory store is shared between tests
        SimplePersistence.class_store.clear()
        items = []

        def request(session, method, url, params, **kwargs):
            assert (method.upper(), url) == ('GET', 'http://localhost:3001/api/history')
            page, limit = params['page'], params['limit']
            response = Response()
            response.status_code = 200
            response._content = json.dumps({
                'items': items[(page - 1) * limit : page * limit],
                'total': len(items),
                'page': page,
                'limit': limit,
                'total_pages': (len(items) + limit - 1) // limit,
            }).encode()
            return response

        with mock.patch('requests.Session.request', request):
            yield items

    def test_fields(self, history, execute_task):
        history += [
            transfer('1'),
            transfer('2', 'Failed', file_name=None, size=None, error='CRC mismatch'),
        ]
        first, second = execute_task('all').entries
        assert first['title'] == '1.mkv'
        assert first['url'] == 'irc://irc.rizon.net/#channel1/Bot1/100'
        assert first['botarr_transfer_id'] == '1'
        assert first['botarr_status'] == 'completed'
        assert first['botarr_size'] == first['content_size'] == 1024
        assert 'botarr_error' not in first

        assert second['title'] == '2'
        assert second['botarr_status'] == 'failed'
        assert second['botarr_error'] == 'CRC mismatch'
        assert 'content_size' not in second

    def test_status_filter_is_applied_before_limit(self, history, execute_task):
        history += [transfer(f'f{i}', 'Failed') for i in range(BotarrHistory.PAGE_SIZE)]
        history += [transfer('1'), transfer('2'), transfer('3')]
        task = execute_task('completed')
        assert [e['title'] for e in task.entries] == ['1.mkv', '2.mkv']

    def test_only_new(self, history, execute_task):
        history.append(transfer('1'))
        assert len(execute_task('only_new').entries) == 1
        assert not execute_task('only_new').entries

        history.insert(0, transfer('2'))
        assert [e['title'] for e in execute_task('only_new').entries] == ['2.mkv']

    def test_only_new_status_change(self, history, execute_task):
        history.append(transfer('1', 'Pending'))
        assert len(execute_task('only_new').entries) == 1
        history[0] = transfer('1', 'Completed')
        assert len(execute_task('only_new').entries) == 1
        assert not execute_task('only_new').entries

    def test_only_new_test_mode(self, history, execute_task):
        history.append(transfer('1'))
        assert len(execute_task('only_new', options={'test': True}).entries) == 1
        assert len(execute_task('only_new').entries) == 1

    def test_only_new_forgets_oldest(self, history, execute_task):
        with mock.patch.object(BotarrHistory, 'MAX_SEEN', 60):
            for start in range(0, 200, 20):
                history[:0] = [transfer(str(i)) for i in range(start, start + 20)]
                assert len(execute_task('only_new').entries) == 20
            assert not execute_task('only_new').entries

    def test_error(self, execute_task):
        with (
            mock.patch('requests.Session.request', side_effect=RequestException('refused')),
            pytest.raises(TaskAbort, match='Failed to fetch Botarr history'),
        ):
            execute_task('all')
