from loguru import logger
from requests import RequestException

from flexget import plugin
from flexget.entry import Entry
from flexget.event import event

logger = logger.bind(name='botarr_history')


class BotarrHistory:
    """Produce entries from the `Botarr <https://github.com/ddonindia/Botarr>`_ download history.

    Useful for monitoring completed or failed downloads, triggering post-processing
    tasks, or building an audit trail of what Botarr has downloaded.

    Each produced entry contains the following fields:

    - ``botarr_transfer_id`` -- unique Botarr transfer UUID
    - ``botarr_status`` -- transfer status in lowercase (e.g. ``completed``, ``failed``, ``downloading``)
    - ``botarr_network`` -- IRC network
    - ``botarr_channel`` -- IRC channel
    - ``botarr_bot`` -- XDCC bot name
    - ``botarr_slot`` -- XDCC pack slot number
    - ``botarr_size`` -- file size in bytes
    - ``content_size`` -- file size in bytes (only present when known)
    - ``botarr_created_at`` -- ISO 8601 timestamp when the transfer was created
    - ``botarr_completed_at`` -- ISO 8601 timestamp when the transfer was last updated
    - ``botarr_error`` -- error message (only present when the transfer failed)

    The newest ``limit`` transfers matching ``status`` are considered on each run.

    When ``only_new`` is enabled (the default), the plugin tracks which transfers it has
    already produced and skips them on subsequent runs. A transfer is produced again when
    its status changes, use ``status: completed`` in post-processing tasks to have them
    fire once per completed download.

    Example::

      botarr_history:
        url: http://localhost:3001

    Full configuration::

      botarr_history:
        url: http://localhost:3001
        status: completed
        limit: 50
        only_new: yes
    """

    schema = {
        'type': 'object',
        'properties': {
            'url': {'type': 'string', 'format': 'url'},
            'status': {
                'type': 'string',
                'enum': ['completed', 'failed', 'cancelled', 'downloading', 'all'],
                'default': 'all',
            },
            'limit': {'type': 'integer', 'minimum': 1, 'default': 50},
            'only_new': {'type': 'boolean', 'default': True},
        },
        'required': ['url'],
        'additionalProperties': False,
    }

    # Number of transfers to request at once
    PAGE_SIZE = 100
    # Minimum number of produced transfers to remember for only_new
    MAX_SEEN = 500

    def _fetch_transfers(self, task, config):
        """Return the newest transfers matching the configured status, keyed by id and status."""
        history_url = f'{config["url"].rstrip("/")}/api/history'
        transfers = {}
        page = 1
        while True:
            params = {'page': page, 'limit': self.PAGE_SIZE}
            try:
                logger.debug('Fetching Botarr history from {} (page {})', history_url, page)
                data = task.requests.get(history_url, params=params).json()
            except RequestException as e:
                raise plugin.PluginError(f'Failed to fetch Botarr history: {e}')

            # Botarr is not able to filter by status
            for item in data.get('items', []):
                status = item['status'].lower()
                if config['status'] in ('all', status):
                    transfers[f'{item["id"]}:{status}'] = item
                    if len(transfers) >= config['limit']:
                        return transfers

            if page >= data.get('total_pages', 1):
                return transfers
            page += 1

    def on_task_input(self, task, config):
        """Fetch Botarr history and return one entry per transfer."""
        transfers = self._fetch_transfers(task, config)

        seen = []
        if config['only_new']:
            seen = task.simple_persistence.get('botarr_seen', [])

        entries = []
        for key, item in transfers.items():
            if key in seen:
                logger.debug('Skipping already-seen transfer: {}', key)
                continue

            network = item.get('network', '')
            channel = item.get('channel', '')
            bot = item.get('bot', '')
            slot = item.get('slot', '')

            entry = Entry(
                title=item.get('file_name') or item['id'],
                url=f'irc://{network}/{channel}/{bot}/{slot}',
            )
            entry['botarr_transfer_id'] = item['id']
            entry['botarr_status'] = item['status'].lower()
            entry['botarr_network'] = network
            entry['botarr_channel'] = channel
            entry['botarr_bot'] = bot
            entry['botarr_slot'] = slot
            entry['botarr_size'] = item.get('size')
            if item.get('size'):
                entry['content_size'] = item['size']
            entry['botarr_created_at'] = item.get('created_at')
            entry['botarr_completed_at'] = item.get('completed_at')
            if item.get('error'):
                entry['botarr_error'] = item['error']

            entries.append(entry)

        if config['only_new'] and not task.options.test:
            # Newest first, everything in the current window has to be remembered
            seen = [*transfers, *(key for key in seen if key not in transfers)]
            task.simple_persistence['botarr_seen'] = seen[: max(self.MAX_SEEN, len(transfers))]

        logger.verbose('Produced {} entries from Botarr history', len(entries))
        return entries


@event('plugin.register')
def register_plugin():
    plugin.register(BotarrHistory, 'botarr_history', api_ver=2)
