from unittest.mock import Mock

import pytest
import requests
from jsonschema import Draft202012Validator

from flexget.components.notify.notifiers.wxpusher import WxPusherNotifier
from flexget.plugin import PluginWarning

CONFIG = {'spt_env': 'FLEXGET_WXPUSHER_SPT'}


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setenv(CONFIG['spt_env'], 'SPT_example')
    post = Mock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {'code': 1000, 'data': [{'code': 1000}]}
    monkeypatch.setattr(requests, 'post', post)
    return post


def test_config():
    validator = Draft202012Validator(WxPusherNotifier.schema)
    validator.validate(CONFIG)
    for invalid in ({}, {'spt_env': ''}, {'spt_env': 'a,b'}, {**CONFIG, 'url': 'other'}):
        assert not validator.is_valid(invalid)


@pytest.mark.parametrize(
    ('title', 'message', 'content'),
    [
        ('FlexGet', '更新 <one> & two', 'FlexGet\n更新 <one> & two'),
        ('Same', 'Same', 'Same'),
        ('', 'message only', 'message only'),
        ('title only', None, 'title only'),
    ],
)
def test_notification(post, title, message, content):
    WxPusherNotifier().notify(title, message, CONFIG)
    post.assert_called_once_with(
        'https://wxpusher.zjiecode.com/api/send/message/simple-push',
        json={'spt': 'SPT_example', 'content': content, 'contentType': 1},
        timeout=(5, 10),
        allow_redirects=False,
    )


@pytest.mark.parametrize('value', [None, 'SPT_', 'other', 'SPT_a,SPT_b'])
def test_bad_token(post, monkeypatch, value):
    if value is None:
        monkeypatch.delenv(CONFIG['spt_env'])
    else:
        monkeypatch.setenv(CONFIG['spt_env'], value)
    with pytest.raises(PluginWarning, match='one WxPusher SPT'):
        WxPusherNotifier().notify('title', 'message', CONFIG)
    post.assert_not_called()


def test_blank_notification(post):
    with pytest.raises(PluginWarning, match='title or message'):
        WxPusherNotifier().notify(' ', '', CONFIG)
    post.assert_not_called()


@pytest.mark.parametrize('status', [307, 403, 500])
def test_http_error(post, status):
    post.return_value.status_code = status
    with pytest.raises(PluginWarning, match=f'HTTP {status}'):
        WxPusherNotifier().notify('title', 'message', CONFIG)
    post.return_value.json.assert_not_called()


@pytest.mark.parametrize(
    'result',
    [
        None,
        [],
        {'code': 1001, 'msg': 'SPT_example'},
        {'code': 1000, 'success': False, 'data': [{'code': 1000}]},
        {'code': 1000},
        {'code': 1000, 'data': []},
        {'code': 1000, 'data': [None]},
        {'code': 1000, 'data': [{'code': 1000}, {'code': 1000}]},
        {'code': 1000, 'data': [{'code': 1000, 'success': False}]},
        {'code': 1000, 'data': [{'code': 1001, 'msg': 'SPT_example'}]},
    ],
)
def test_rejected_or_missing_result(post, result):
    post.return_value.json.return_value = result
    with pytest.raises(PluginWarning, match='WxPusher did not') as exc:
        WxPusherNotifier().notify('title', 'message', CONFIG)
    assert 'SPT_example' not in str(exc.value)


@pytest.mark.parametrize('timeout', [False, True])
def test_no_retry_or_sensitive_error(post, timeout):
    if timeout:
        post.side_effect = requests.Timeout('SPT_example')
    else:
        post.return_value.json.side_effect = ValueError('SPT_example')
    with pytest.raises(PluginWarning, match='request failed') as exc:
        WxPusherNotifier().notify('title', 'message', CONFIG)
    assert 'SPT_example' not in str(exc.value)
    post.assert_called_once()
