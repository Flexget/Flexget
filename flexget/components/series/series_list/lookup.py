"""Search for series by partial name, to help the user pick the correct one when adding to a list."""

from __future__ import annotations

from loguru import logger

from flexget.components.trakt.db import get_api_url, get_session
from flexget.components.tvmaze.api_tvmaze import tvmaze_lookup
from flexget.utils import requests

logger = logger.bind(name='series_list')

MAX_RESULTS = 10


def _result(provider, title, year, **identifiers):
    return {
        'provider': provider,
        'title': title,
        'year': year,
        'series_identifiers': {name: value for name, value in identifiers.items() if value},
    }


def search_trakt(query: str) -> list[dict]:
    try:
        results = (
            get_session()
            .get(get_api_url('search', 'show'), params={'query': query, 'limit': MAX_RESULTS})
            .json()
        )
    except requests.RequestException as e:
        raise LookupError(f'Searching trakt failed: {e}')
    shows = [result['show'] for result in results]
    return [
        _result(
            'trakt',
            show['title'],
            show['year'],
            trakt_show_id=show['ids']['trakt'],
            tvdb_id=show['ids'].get('tvdb'),
        )
        for show in shows
    ]


def search_tvmaze(query: str) -> list[dict]:
    shows = [result['show'] for result in tvmaze_lookup('/search/shows', params={'q': query})]
    return [
        _result(
            'tvmaze',
            show['name'],
            int(show['premiered'][:4]) if show['premiered'] else None,
            tvmaze_id=show['id'],
            tvdb_id=show['externals'].get('thetvdb'),
        )
        for show in shows[:MAX_RESULTS]
    ]


def search_series(query: str) -> list[dict]:
    """Return results from the first provider that has any.

    Trakt is preferred, as TVMaze does not find series by partially typed words.

    :raises LookupError: If all of the providers failed
    """
    providers = (search_trakt, search_tvmaze)
    errors = []
    for search in providers:
        try:
            results = search(query)
        except LookupError as e:
            logger.warning('Series search failed, trying the next provider if any: {}', e)
            errors.append(str(e))
            continue
        if results:
            return results
    if len(errors) == len(providers):
        raise LookupError('; '.join(errors))
    return []
