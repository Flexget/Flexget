import re

from loguru import logger

from flexget import plugin
from flexget.entry import Entry
from flexget.event import event
from flexget.task import TaskAbort
from flexget.utils.cached_input import cached

from .api_myepisodes import (
    SITE_URL,
    MyEpisodesApi,
    MyEpisodesError,
    build_schema,
    raise_unexpected_errors,
)

logger = logger.bind(name='myepisodes_list')

# MyEpisodes writes a year as "Show (2005)"
YEAR_SUFFIX = re.compile(r'\s+\(\d{4}\)$')


class MyEpisodesList:
    """Create an entry for each show in your myepisodes.com show list.

    Uses the official MyEpisodes API. Create an API key at https://www.myepisodes.com/api-keys/.
    The ``read`` scope is enough, and a read-only key can't change your account if it leaks.

    Keep the key out of the config with the ``variables`` plugin: put it in a separate file
    (``myepisodes: {api_key: myeps_...}``) that only you can read, e.g. ``chmod 600``.

    Example::

        variables: secrets.yml

        myepisodes_list:
          api_key: '{? myepisodes.api_key ?}'
          strip_dates: yes      # remove a trailing year, e.g. "Show (2005)" -> "Show"
          include_ignored: yes  # also list the shows you have dismissed

    Each entry has ``title``, ``url``, ``series_name``, ``myepisodes_id`` and
    ``myepisodes_status``.
    """

    schema = build_schema(
        strip_dates={'type': 'boolean', 'default': False},
        include_ignored={'type': 'boolean', 'default': False},
    )

    @cached('myepisodes_list')
    @plugin.internet(logger)
    def on_task_input(self, task, config):
        api = MyEpisodesApi(config['api_key'], session=task.requests)
        ignored = 'all' if config['include_ignored'] else '0'

        entries = []
        try:
            for show in api.iter_my_shows(ignored=ignored):
                if not show.get('showid') or not show.get('showname'):
                    logger.debug('Skipping MyEpisodes show without an id or name: {}', show)
                    continue
                try:
                    entries.append(self._make_entry(show, config['strip_dates']))
                except TaskAbort:
                    raise
                except Exception:
                    # Unexpected data for one show: skip it and still list the others
                    logger.exception('Skipping MyEpisodes show that could not be read: {}', show)
                    if raise_unexpected_errors(task):
                        raise
        except MyEpisodesError as e:
            raise plugin.PluginError(str(e), logger)

        if not entries:
            logger.warning(
                'No shows found on myepisodes.com list. Maybe you need to add some first?'
            )

        return entries

    @staticmethod
    def _make_entry(show: dict, strip_dates: bool) -> Entry:
        showid = show['showid']
        name = show['showname']
        if strip_dates:
            name = YEAR_SUFFIX.sub('', name)

        status = show.get('status')

        # The API's own `url` field comes in several inconsistent forms, so build the URL from the id
        entry = Entry(title=name, url=f'{SITE_URL}/epsbyshow/{showid}')
        entry['series_name'] = name
        entry['myepisodes_id'] = showid
        entry['myepisodes_status'] = status.get('name') if isinstance(status, dict) else status
        return entry


@event('plugin.register')
def register_plugin():
    plugin.register(MyEpisodesList, 'myepisodes_list', api_ver=2, interfaces=['task'])
