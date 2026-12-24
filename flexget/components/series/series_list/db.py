"""Helpers for finding the series that an entry is about. The models are with the rest of the series models."""

from __future__ import annotations

import re

from sqlalchemy import or_

from flexget import plugin
from flexget.components.series.db import (
    AlternateNames,
    Series,
    SeriesIdentifier,
    SeriesList,
    SeriesListMember,
    supported_identifiers,
)
from flexget.components.series.utils import normalize_series_name
from flexget.entry import Entry
from flexget.utils.tools import split_title_year


def get_series_name(entry) -> str:
    """Return name of the series, including the year when it is known.

    This is the name used for the series in the database and in the generated series configuration.
    """
    name = entry.get('series_name')
    if not name:
        # The title may be a release name. Guess with a separate entry to avoid modifying the original.
        guess = Entry(title=entry['title'], url='')
        guessed = plugin.get('metainfo_series', 'series_list').guess_entry(guess)
        name = guess['series_name'] if guessed else entry['title']
    year = entry.get('series_year')
    if year and split_title_year(name).year != year:
        return f'{name} ({year})'
    return name


def get_list_by_name(name: str, session) -> SeriesList | None:
    return session.query(SeriesList).filter(SeriesList.name == name).one_or_none()


def get_identifiers(entry) -> dict[str, int | str]:
    return {name: entry[name] for name in supported_identifiers() if entry.get(name)}


def find_series(entry, session, list_id: int | None = None) -> Series | None:
    """Find the series an entry is about, primarily by identifiers and then by name.

    :param list_id: Only consider series on this list
    """
    query = session.query(Series)
    if list_id is not None:
        query = query.filter(Series.list_memberships.any(SeriesListMember.list_id == list_id))
    for id_name, value in get_identifiers(entry).items():
        identifier = (SeriesIdentifier.name == id_name) & (SeriesIdentifier.value == str(value))
        series = query.filter(Series._identifiers.any(identifier)).first()
        if series:
            return series
    name = get_series_name(entry)
    return query.filter(
        or_(Series.name == name, Series.alternate_names.any(AlternateNames.alt_name == name))
    ).first()


def find_similar(name: str, session) -> list[Series]:
    """Find series that differ from the name only by one of them not having a year.

    They may be the same series, as `Castle` and `Castle (2009)`, but it can not be known for sure.
    """
    bare_name, year = split_title_year(name)
    if year:
        return session.query(Series).filter(Series.name == bare_name).all()
    prefix = normalize_series_name(name) + ' '
    candidates = session.query(Series).filter(
        Series._name_normalized.startswith(prefix, autoescape=True)
    )
    return [s for s in candidates if re.fullmatch(r'[12]\d{3}', s.name_normalized[len(prefix) :])]


def create_series(name: str, session) -> Series:
    series = Series()
    series.name = name
    session.add(series)
    return series


def add_to_list(series: Series, series_list: SeriesList) -> None:
    series_list.members.append(SeriesListMember(series=series))


def to_entry(member: SeriesListMember) -> Entry:
    name = member.series.name
    entry = Entry(title=name, url=f'mock://localhost/series_list/{member.series_id}')
    entry['series_name'] = name
    entry['added'] = member.added
    # A number without parentheses may be a part of the name, eg. `Space 1999`
    if name.endswith(')') and (year := split_title_year(name).year):
        entry['series_year'] = year
    entry.update(member.series.identifiers)
    return entry
