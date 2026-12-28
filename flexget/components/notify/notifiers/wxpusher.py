import os
import re
from http import HTTPStatus

import requests

from flexget import plugin
from flexget.event import event
from flexget.plugin import PluginWarning

plugin_name = 'wxpusher'


class WxPusherNotifier:
    """Send a plain text notification using a WxPusher Simple Push Token (SPT).

    Set one token in the FlexGet process environment. Use the variable name
    in the task configuration, so the token stays out of the rendered config.
    Both title and message are sent to WxPusher. Use fixed text to omit task details.

    Example::

        notify:
          abort:
            title: FlexGet
            message: A task stopped. Check FlexGet for details.
            via:
              - wxpusher:
                  spt_env: FLEXGET_WXPUSHER_SPT
    """

    schema = {
        'type': 'object',
        'properties': {'spt_env': {'type': 'string', 'pattern': '^[A-Za-z_][A-Za-z0-9_]*$'}},
        'required': ['spt_env'],
        'additionalProperties': False,
    }

    @staticmethod
    def _accepted(result):
        return (
            isinstance(result, dict)
            and result.get('code') == 1000
            and result.get('success', True) is True
        )

    def notify(self, title, message, config):
        token = os.getenv(config['spt_env'], '').strip()
        if not re.fullmatch(r'SPT_[A-Za-z0-9_-]+', token):
            raise PluginWarning('Set one WxPusher SPT in the configured environment variable')

        # Entry notifications can use the same entry title for both fields.
        parts = [title, message] if title != message else [message]
        content = '\n'.join(part for part in parts if part and part.strip())
        if not content:
            raise PluginWarning('WxPusher needs a title or message')

        # FlexGet's request wrapper logs JSON bodies at debug level, including the token.
        try:
            response = requests.post(
                'https://wxpusher.zjiecode.com/api/send/message/simple-push',
                json={'spt': token, 'content': content, 'contentType': 1},
                timeout=(5, 10),
                allow_redirects=False,
            )
            if response.status_code != HTTPStatus.OK:
                raise PluginWarning(f'WxPusher returned HTTP {response.status_code}')
            result = response.json()
        except (requests.RequestException, ValueError, RecursionError):
            raise PluginWarning('WxPusher request failed or returned invalid JSON') from None

        if not self._accepted(result):
            raise PluginWarning('WxPusher did not accept the notification')
        recipients = result.get('data')
        if (
            not isinstance(recipients, list)
            or len(recipients) != 1
            or not self._accepted(recipients[0])
        ):
            raise PluginWarning('WxPusher did not confirm acceptance for the recipient')


@event('plugin.register')
def register_plugin():
    plugin.register(WxPusherNotifier, plugin_name, api_ver=2, interfaces=['notifiers'])
