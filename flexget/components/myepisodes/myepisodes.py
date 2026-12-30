from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from flexget import plugin
from flexget.event import event
from flexget.task import TaskAbort

from .api_myepisodes import MyEpisodesApi, MyEpisodesError, build_schema
from .db import MyEpisodesInfo

if TYPE_CHECKING:
    from collections.abc import Container

logger = logger.bind(name='myepisodes')

# Entry fields holding an external id, and the matching key in a MyEpisodes show's `external`.
# They are only used when already on the entry (e.g. set with `set`); no lookup is triggered.
EXTERNAL_ID_FIELDS = (('tvdb_id', 'thetvdb'), ('tvmaze_series_id', 'tvmaze'))
# How many candidates to list when a show can't be matched
MAX_CANDIDATES_SHOWN = 10


class MyEpisodes:
    """Mark accepted series episodes as acquired in your myepisodes.com account.

    Uses the official MyEpisodes API. Create an API key with the ``write`` scope at
    https://www.myepisodes.com/api-keys/.

    Keep the key out of the config with the ``variables`` plugin, as in the examples below: put
    it in a separate file (``myepisodes: {api_key: myeps_...}``) that only you can read, e.g.
    ``chmod 600``.

    The show is found, in this order, by:

    1. a ``myepisodes_id`` field on the entry. It is used as given, without any lookup.
    2. a ``tvdb_id`` or ``tvmaze_series_id`` already on the entry, compared with the results of
       a MyEpisodes catalogue search for the series name.
    3. a previous match of the name, remembered in the database. Not used if the entry has one
       of the ids above.
    4. a show you follow with the same name.
    5. a search of the MyEpisodes catalogue for the same name.

    Shows found by 2, 4 or 5 are only marked if you follow them; dismissed shows are not marked.
    A ``myepisodes_id`` or a remembered match is used without checking that.

    Names are compared as written, ignoring only case and extra spaces. MyEpisodes names come
    from TVMaze and may differ from the names you use, e.g. a year such as
    ``Dark Matter (2024)`` or a country such as ``The Office (US)``. Either use the MyEpisodes
    spelling as the series name, or set ``myepisodes_id``. Some shows have several versions
    with the same name on MyEpisodes; those always need ``myepisodes_id``.

    Earlier versions of this plugin looked up the TVDB series name and searched MyEpisodes
    using that. The plugin now uses the entry's ``series_name``, so a show
    that was found through its' TVDB name may now need its' ``myepisodes_id`` explicitly configured
    using the set plugin.

    Example::

        variables: secrets.yml

        tasks:
          tvshows:
            series:
              - human target
              - chuck
            myepisodes:
              api_key: '{? myepisodes.api_key ?}'

    If a show isn't matched, set its MyEpisodes id with the ``set`` plugin. The id is the
    number in the show's URL on myepisodes.com, e.g. ``/epsbyshow/5111/...``::

        tasks:
          tvshows:
            series:
              - human target:
                  set:
                    myepisodes_id: 5111
              - chuck
            myepisodes:
              api_key: '{? myepisodes.api_key ?}'
    """

    schema = build_schema()

    def __init__(self):
        self._api = None
        self._my_shows = None
        # Result of each lookup in this run, an id or why there is none, so it is done only once
        self._lookups = {}

    @plugin.priority(plugin.PRIORITY_LAST)
    def on_task_output(self, task, config):
        """Mark all accepted episodes as acquired on MyEpisodes."""
        if not task.accepted:
            return

        self._api = MyEpisodesApi(config['api_key'], session=task.requests)
        self._my_shows = None
        self._lookups = {}
        warned = set()

        # Marking happens after the download, so a problem here never fails the entry (that
        # would download it again) and never aborts the task (that would skip the learn phase).
        for entry in task.accepted:
            try:
                self._process_entry(task, entry)
            except plugin.PluginWarning as warning:
                # Episodes of the same show fail for the same reason: say it once per run
                if warning.value in warned:
                    logger.debug('Skipping `{}`: {}', entry['title'], warning.value)
                else:
                    warned.add(warning.value)
                    warning.logger.warning(warning.value)
            except MyEpisodesError as e:
                if e.is_auth_error:
                    # The same key is used for every entry, so stop here
                    logger.error(str(e))
                    return
                if e.is_rate_limited:
                    # Every further entry would wait and be refused too
                    logger.warning('{}. Not marking the remaining episodes.', e)
                    return
                logger.warning('Could not mark `{}` as acquired: {}', entry['title'], e)
            except TaskAbort:
                raise
            except Exception:
                # Anything else is a bug or unexpected API data: log it and go on to the next
                # entry rather than let it abort the task
                logger.exception('Could not mark `{}` as acquired', entry['title'])

    def _process_entry(self, task, entry):
        self._validate_entry(entry)
        myepisodes_id = self._lookup_myepisodes_id(task.session, entry)
        entry['myepisodes_id'] = myepisodes_id
        self._mark_episode_acquired(task, entry)

    @staticmethod
    def _validate_entry(entry):
        """Check that an entry has the fields needed to mark it on MyEpisodes.

        :raises plugin.PluginWarning: If a field is missing.
        """
        if any(
            entry.get(field) is None
            for field in ('series_name', 'series_season', 'series_episode')
        ):
            raise plugin.PluginWarning(
                f"Can't mark entry `{entry['title']}` in myepisodes without series_season, "
                'series_episode and series_name fields',
                logger,
            )

    def _lookup_myepisodes_id(self, db_session, entry) -> int:
        """Find the MyEpisodes show id for the entry.

        :return: The show id.
        :raises plugin.PluginWarning: If the show can't be found, or is not followed.
        """
        # An id set on the entry (by the user, or by myepisodes_list) always wins
        if entry.get('myepisodes_id', eval_lazy=False) is not None:
            return self._parse_id(entry)

        # The database only knows names, which can't tell apart shows with the same name. So it is
        # neither read nor written when the entry has an external id.
        ids = external_ids(entry)
        if not ids:
            myepisodes_id = self._retrieve_id_from_database(db_session, entry)
            if myepisodes_id:
                return myepisodes_id

        key = (entry['series_name'].lower(), *ids.items())
        if key not in self._lookups:
            try:
                self._lookups[key] = self._match_show(entry)
            except plugin.PluginWarning as warning:
                self._lookups[key] = warning.value
        result = self._lookups[key]
        if isinstance(result, str):
            raise plugin.PluginWarning(result, logger)

        if not ids:
            self._save_id(db_session, entry['series_name'], result)
        return result

    @staticmethod
    def _parse_id(entry) -> int:
        value = entry['myepisodes_id']
        try:
            myepisodes_id = int(value)
        except (TypeError, ValueError):
            myepisodes_id = 0
        if isinstance(value, bool) or myepisodes_id <= 0:
            raise plugin.PluginWarning(
                f'Invalid myepisodes_id `{value}` for `{entry["title"]}`, it must be a positive number',
                logger,
            )
        return myepisodes_id

    @staticmethod
    def _retrieve_id_from_database(db_session, entry) -> int | None:
        info = (
            db_session
            .query(MyEpisodesInfo)
            .filter(MyEpisodesInfo.series_name == entry['series_name'].lower())
            .first()
        )
        return info.myepisodes_id if info else None

    @staticmethod
    def _save_id(db_session, series_name, myepisodes_id):
        """Remember the show id for this series name, so it isn't looked up again."""
        series_name = series_name.lower()
        db_item = (
            db_session
            .query(MyEpisodesInfo)
            .filter(MyEpisodesInfo.myepisodes_id == myepisodes_id)
            .first()
        )
        if db_item:
            logger.debug(
                'Changing name to `{}` for series with myepisodes_id {}',
                series_name,
                myepisodes_id,
            )
            db_item.series_name = series_name
        else:
            db_session.add(MyEpisodesInfo(series_name, myepisodes_id))

    def _followed_shows(self) -> dict[int, dict]:
        """Return the followed shows (not the dismissed ones), by id. Loaded once."""
        if self._my_shows is None:
            self._my_shows = {
                int(show['showid']): show
                for show in self._api.iter_my_shows(ignored='all')
                if show.get('showid') and not show.get('ignored')
            }
        return self._my_shows

    def _match_show(self, entry) -> int:
        """Find the entry's show among the followed shows, then in the catalogue.

        :raises plugin.PluginWarning: If the show can't be found, or is not followed.
        """
        followed = self._followed_shows()
        # Followed shows come without external ids, so an entry that has one needs the catalogue
        if not external_ids(entry):
            myepisodes_id = match_by_name(entry, list(followed.values()))
            if myepisodes_id is not None:
                return myepisodes_id
        myepisodes_id = self._search_catalogue(entry)
        if myepisodes_id not in followed:
            raise plugin.PluginWarning(
                f'`{entry["series_name"]}` (myepisodes id {myepisodes_id}) is not in your '
                'MyEpisodes show list. Follow it on myepisodes.com to have its episodes marked.',
                logger,
            )
        return myepisodes_id

    def _search_catalogue(self, entry) -> int:
        """Search the MyEpisodes catalogue for the entry's show.

        :raises plugin.PluginWarning: If there is no single match.
        """
        candidates = {}
        for show in self._api.search_shows(entry['series_name']):
            if show.get('showid'):
                candidates[int(show['showid'])] = show

        myepisodes_id = select_show(entry, list(candidates.values()), self._followed_shows())
        if myepisodes_id is not None:
            return myepisodes_id

        if not candidates:
            raise plugin.PluginWarning(
                f'No show named `{entry["series_name"]}` found on MyEpisodes. '
                'Set `myepisodes_id` on the entry to mark it.',
                logger,
            )
        listed = ', '.join(
            f'{show.get("showname")} ({showid})'
            for showid, show in list(candidates.items())[:MAX_CANDIDATES_SHOWN]
        )
        raise plugin.PluginWarning(
            f'Could not tell which MyEpisodes show is `{entry["series_name"]}`. '
            f'Set `myepisodes_id` on the entry to one of: {listed}',
            logger,
        )

    def _mark_episode_acquired(self, task, entry):
        myepisodes_id = entry['myepisodes_id']
        season = entry['series_season']
        episode = entry['series_episode']
        label = f'S{int(season):02d}E{int(episode):02d} of `{entry["series_name"]}`'

        if task.options.test:
            logger.info('Would mark {} as acquired (myepisodes id {}).', label, myepisodes_id)
            return

        self._api.mark_acquired(myepisodes_id, season, episode)
        logger.info('Marked {} as acquired.', label)


def external_ids(entry) -> dict[str, str]:
    """Return the external ids already on the entry, by their key in a show's `external`."""
    return {
        key: str(entry.get(field, eval_lazy=False))
        for field, key in EXTERNAL_ID_FIELDS
        if entry.get(field, eval_lazy=False)
    }


def same_name(a: str | None, b: str | None) -> bool:
    """Compare two show names, ignoring case and extra spaces."""
    return ' '.join((a or '').casefold().split()) == ' '.join((b or '').casefold().split())


def match_by_name(entry, shows: list[dict]) -> int | None:
    """Find the single show with the same name as the entry's ``series_name``.

    :return: The show id, or None if no show, or more than one, has that name.
    """
    matches = {
        int(show['showid'])
        for show in shows
        if same_name(show.get('showname'), entry['series_name'])
    }
    return matches.pop() if len(matches) == 1 else None


def select_show(entry, shows: list[dict], followed: Container[int] = ()) -> int | None:
    """Pick the show matching the entry from catalogue search results.

    A show whose TheTVDB or TVMaze id equals an id already on the entry wins. Otherwise the
    single show with the same name is picked, looking at followed shows first. Shows whose
    external id differs from the entry's are never picked by name.

    :param entry: The entry.
    :param shows: Shows returned by the catalogue search.
    :param followed: Ids of the shows followed on the account.
    :return: The show id, or None if there is no single match.
    """
    wanted = external_ids(entry)
    for key, value in wanted.items():
        matches = {
            int(show['showid'])
            for show in shows
            if str((show.get('external') or {}).get(key)) == value
        }
        if len(matches) == 1:
            return matches.pop()

    possible = [
        show
        for show in shows
        if all(
            str((show.get('external') or {}).get(key) or value) == value
            for key, value in wanted.items()
        )
    ]
    myepisodes_id = match_by_name(entry, [s for s in possible if int(s['showid']) in followed])
    return myepisodes_id if myepisodes_id is not None else match_by_name(entry, possible)


@event('plugin.register')
def register_plugin():
    plugin.register(MyEpisodes, 'myepisodes', api_ver=2)
