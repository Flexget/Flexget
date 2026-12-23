from __future__ import annotations

from datetime import datetime

from loguru import logger
from sqlalchemy import JSON, ForeignKey, String, and_, cast, func, or_
from sqlalchemy.orm import Mapped, mapped_column, relationship

from flexget import plugin
from flexget.db_schema import versioned_base
from flexget.entry import Entry
from flexget.utils.tools import split_title_year

logger = logger.bind(name='series_list')
Base = versioned_base('series_list', 0)


def supported_ids() -> list[str]:
    """Return the series identifier fields registered by the series metainfo plugins."""
    return [p.instance.series_identifier for p in plugin.get_plugins(interface='series_metainfo')]


def normalize_begin(begin: str | int | None) -> str | None:
    """Return a valid episode or season identifier in the form it is stored in."""
    return None if begin is None else str(begin).upper()


def get_name_and_year(entry) -> tuple[str, int | None]:
    """Return name and year of the series, with the year separated from the name when it is certain to be one.

    Names such as `Space 1999` are left alone, unless `series_year` confirms that the number is a year.
    """
    name = entry.get('series_name')
    if not name:
        # The title may be a release name. Guess with a separate entry to avoid modifying the original.
        guess = Entry(title=entry['title'], url='')
        guessed = plugin.get('metainfo_series', 'series_list').guess_entry(guess)
        name = guess['series_name'] if guessed else entry['title']
    year = entry.get('series_year')
    bare_name, name_year = split_title_year(name)
    if name_year and (name_year == year or name.endswith(f'({name_year})')):
        return bare_name, name_year
    return name, year


class SeriesListList(Base):
    __tablename__ = 'series_list_lists'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    added: Mapped[datetime] = mapped_column(default=datetime.now)
    series: Mapped[list[SeriesListSeries]] = relationship(
        back_populates='list_', cascade='all, delete-orphan'
    )

    def __repr__(self):
        return f'<SeriesListList,name={self.name},id={self.id}>'

    def to_dict(self):
        return {'id': self.id, 'name': self.name, 'added_on': self.added}


class SeriesListSeries(Base):
    __tablename__ = 'series_list_series'
    id: Mapped[int] = mapped_column(primary_key=True)
    added: Mapped[datetime] = mapped_column(default=datetime.now)
    title: Mapped[str]
    year: Mapped[int | None]
    # Maps identifier field name to its value. JSON retains the type of the value.
    ids: Mapped[dict] = mapped_column(JSON, default=dict)
    # First episode or season to get, or None to not have an opinion on it
    begin: Mapped[str | None]
    list_id: Mapped[int] = mapped_column(ForeignKey(SeriesListList.id), index=True)
    list_: Mapped[SeriesListList] = relationship(back_populates='series')

    def __repr__(self):
        return f'<SeriesListSeries title={self.title},year={self.year},list_id={self.list_id}>'

    def to_entry(self, strip_year: bool = False) -> Entry:
        entry = Entry(title=self.title, url=f'mock://localhost/series_list/{self.id}')
        entry['series_name'] = self.title
        entry['added'] = self.added
        if self.year:
            entry['series_year'] = self.year
            # Year is stored separately from the title
            if not strip_year:
                entry['title'] = f'{self.title} ({self.year})'
        entry.update(self.ids)
        if self.begin:
            # The configure_series plugin uses this as the `begin` setting of the series
            entry['configure_series_begin'] = self.begin
        return entry

    def to_dict(self):
        return {
            'id': self.id,
            'added_on': self.added,
            'title': self.title,
            'year': self.year,
            'list_id': self.list_id,
            'series_identifiers': self.ids,
            'begin': self.begin,
        }


def get_list_by_name(name: str, session) -> SeriesListList | None:
    return session.query(SeriesListList).filter(SeriesListList.name == name).one_or_none()


def find_series(list_id: int, entry, session) -> SeriesListSeries | None:
    """Find the series corresponding to an entry, primarily by identifiers and then by name and year."""
    query = session.query(SeriesListSeries).filter(SeriesListSeries.list_id == list_id)
    for id_name in supported_ids():
        if not entry.get(id_name):
            continue
        # Compare as strings, the same id may be an int or a string depending on where the entry came from
        db_id = cast(SeriesListSeries.ids[id_name].as_string(), String)
        series = query.filter(db_id == str(entry[id_name])).first()
        if series:
            return series

    def matches(name, year):
        return and_(
            func.lower(SeriesListSeries.title) == func.lower(name), SeriesListSeries.year == year
        )

    name, year = get_name_and_year(entry)
    condition = matches(name, year)
    # Release names have the year without parentheses, eg. `Castle 2009`
    bare_name, name_year = split_title_year(name)
    if name_year:
        condition = or_(condition, matches(bare_name, name_year))
    return query.filter(condition).first()
