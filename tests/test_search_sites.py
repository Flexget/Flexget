from unittest import mock

import pytest

from flexget.components.sites.sites import hebits
from flexget.components.sites.sites.limetorrents import Limetorrents
from flexget.components.sites.sites.site_1337x import Site1337x
from flexget.entry import Entry

PAGE_1337X = b"""
<div class="table-list-wrap"><table><tr>
  <td><a href="/torrent/1/debian/">debian</a></td>
  <td class="seeds">2</td><td class="leeches">1</td><td class="coll-4">1 GB</td>
</tr></table></div>
"""


@pytest.fixture
def task():
    task = mock.Mock()
    task.requests.get.return_value.content = b''
    return task


@pytest.mark.parametrize(
    ('config', 'request_url', 'entry_url'),
    [
        (True, 'http://1337x.to/search/debian/1/', 'http://1337x.to/torrent/1/debian/'),
        (
            {'url': 'https://example.com', 'order_by': 'seeders'},
            'https://example.com/sort-search/debian/seeders/desc/1/',
            'https://example.com/torrent/1/debian/',
        ),
    ],
)
def test_1337x_urls(task, config, request_url, entry_url):
    task.requests.get.return_value.content = PAGE_1337X
    entries = Site1337x().search(task, Entry('debian', ''), config)
    task.requests.get.assert_called_once_with(request_url)
    assert [e['url'] for e in entries] == [entry_url]


def test_limetorrents_url(task):
    Limetorrents().search(task, Entry('Debian 12', ''), True)
    task.requests.get.assert_called_once_with('https://www.limetorrents.cc/search/all/debian-12/')


@pytest.mark.parametrize(
    ('options', 'expected'),
    [
        ({}, {'plain', 'free', 'free double', 'triple'}),
        ({'free': False}, {'plain', 'free', 'free double', 'triple'}),
        ({'free': True}, {'free', 'free double'}),
        ({'free': True, 'double': True}, {'free double'}),
        ({'triple': True}, {'triple'}),
    ],
)
def test_hebits_promotions(task, options, expected):
    results = [
        {
            'torrents': [
                {
                    'torrentId': i,
                    'seeders': 1,
                    'leechers': 1,
                    'size': 1,
                    'release': title,
                    'isFreeleech': 'free' in title,
                    'isUploadX2': 'double' in title,
                    'isUploadX3': 'triple' in title,
                }
            ]
        }
        for i, title in enumerate(['plain', 'free', 'free double', 'triple'])
    ]
    config = {'userid': 1, 'session': 'x', 'order_by': 'time', 'order_desc': True, **options}
    with (
        mock.patch.object(hebits, 'requests') as requests,
        mock.patch.object(
            hebits.SearchHeBits,
            '_fetch_account_info',
            return_value={'authkey': 'a', 'passkey': 'p'},
        ),
    ):
        requests.get.return_value.json.return_value = {
            'status': 'success',
            'response': {'results': results},
        }
        entries = hebits.SearchHeBits().search(task, Entry('x', '', search_strings=['x']), config)
    assert {e['title'] for e in entries} == expected
