from collections.abc import MutableSet

from loguru import logger

from flexget import plugin
from flexget.event import event
from flexget.manager import Session

from . import db

logger = logger.bind(name='series_list')


class SeriesList(MutableSet):
    def __init__(self, config):
        if not isinstance(config, dict):
            config = {'list_name': config}
        self.list_name = config['list_name']
        self.strip_year = config.get('strip_year', False)
        with Session() as session:
            if not self._db_list(session):
                session.add(db.SeriesListList(name=self.list_name))

    def _from_iterable(self, it):
        return set(it)

    def _db_list(self, session):
        return db.get_list_by_name(self.list_name, session)

    def _find_entry(self, entry, session):
        return db.find_series(self._db_list(session).id, entry, session)

    def __iter__(self):
        with Session() as session:
            return iter([s.to_entry(self.strip_year) for s in self._db_list(session).series])

    def __len__(self):
        with Session() as session:
            return len(self._db_list(session).series)

    def __contains__(self, entry):
        with Session() as session:
            return self._find_entry(entry, session) is not None

    def add(self, entry):
        with Session() as session:
            name, year = db.get_name_and_year(entry)
            ids = {key: entry[key] for key in db.supported_ids() if entry.get(key)}
            series = self._find_entry(entry, session)
            if series:
                logger.debug('refreshing {}', series)
                series.year = series.year or year
                series.ids = {**series.ids, **ids}
            else:
                logger.debug('adding series {} ({})', name, year)
                list_id = self._db_list(session).id
                session.add(db.SeriesListSeries(title=name, year=year, ids=ids, list_id=list_id))

    def discard(self, entry):
        with Session() as session:
            series = self._find_entry(entry, session)
            if series:
                logger.debug('deleting {}', series)
                session.delete(series)

    def get(self, entry):
        with Session() as session:
            series = self._find_entry(entry, session)
            return series.to_entry(self.strip_year) if series else None

    @property
    def immutable(self):
        return False

    @property
    def online(self):
        """Whether the list is an online service, in which case it is not modified in test mode."""
        return False


class PluginSeriesList:
    """Store series in a local managed list.

    Entries are identified by series identifiers such as `tvdb_id`, then by series name and year.
    Name is parsed from the title if the entry does not have `series_name`.

    Example, follow everything on the list::

      configure_series:
        from:
          series_list: my shows

    A series may have `begin`, set through the API or the CLI, which `configure_series` applies to the series.
    """

    schema = {
        'oneOf': [
            {'type': 'string'},
            {
                'type': 'object',
                'properties': {'list_name': {'type': 'string'}, 'strip_year': {'type': 'boolean'}},
                'required': ['list_name'],
                'additionalProperties': False,
            },
        ]
    }

    @staticmethod
    def get_list(config):
        return SeriesList(config)

    def on_task_input(self, task, config):
        return list(SeriesList(config))


@event('plugin.register')
def register_plugin():
    plugin.register(PluginSeriesList, 'series_list', api_ver=2, interfaces=['task', 'list'])
