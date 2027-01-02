from collections.abc import MutableSet

from loguru import logger

from flexget import plugin
from flexget.event import event
from flexget.manager import Session

from . import db

logger = logger.bind(name='series_list')


class SeriesList(MutableSet):
    def __init__(self, list_name):
        self.list_name = list_name
        with Session() as session:
            if not self._db_list(session):
                session.add(db.SeriesList(name=self.list_name))

    def _from_iterable(self, it):
        return set(it)

    def _db_list(self, session):
        return db.get_list_by_name(self.list_name, session)

    def _find_entry(self, entry, session):
        return db.find_series(entry, session, list_id=self._db_list(session).id)

    def __iter__(self):
        with Session() as session:
            return iter([db.to_entry(member) for member in self._db_list(session).members])

    def __len__(self):
        with Session() as session:
            return len(self._db_list(session).members)

    def __contains__(self, entry):
        with Session() as session:
            return self._find_entry(entry, session) is not None

    def add(self, entry):
        with Session() as session:
            series = self._find_entry(entry, session)
            if not series:
                # The series may be known already, from another list or from the config of a task
                series = db.find_series(entry, session) or db.create_series(
                    db.get_series_name(entry), session
                )
                logger.debug('adding {} to list {}', series, self.list_name)
                db.add_to_list(series, self._db_list(session))
            series.identifiers = {**series.identifiers, **db.get_identifiers(entry)}

    def discard(self, entry):
        with Session() as session:
            series = self._find_entry(entry, session)
            if series:
                logger.debug('removing {} from list {}', series, self.list_name)
                session.delete(
                    session.get(db.SeriesListMember, (self._db_list(session).id, series.id))
                )

    def get(self, entry):
        with Session() as session:
            series = self._find_entry(entry, session)
            if not series:
                return None
            return db.to_entry(
                session.get(db.SeriesListMember, (self._db_list(session).id, series.id))
            )

    @property
    def immutable(self):
        return False

    @property
    def online(self):
        """Whether the list is an online service, in which case it is not modified in test mode."""
        return False


class PluginSeriesList:
    """Keep series in a local managed list.

    The series on the list are the same ones the `series` plugin uses, a list is a named group of them. Begin, for
    example, can be set for a series on a list before any task follows it.

    Entries are identified by series identifiers such as `tvdb_id`, then by series name including the year.
    Name is parsed from the title if the entry does not have `series_name`.

    Example, follow everything on the list::

      configure_series:
        from:
          series_list: my shows
    """

    schema = {'type': 'string'}

    @staticmethod
    def get_list(config):
        return SeriesList(config)

    def on_task_input(self, task, config):
        return list(SeriesList(config))


@event('plugin.register')
def register_plugin():
    plugin.register(PluginSeriesList, 'series_list', api_ver=2, interfaces=['task', 'list'])
