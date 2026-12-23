from argparse import ArgumentParser, ArgumentTypeError

from flexget import options, plugin
from flexget.entry import Entry
from flexget.event import event
from flexget.manager import Session
from flexget.plugin import DependencyError
from flexget.terminal import TerminalTable, console, table_parser
from flexget.utils.tools import parse_episode_identifier

from . import db
from .series_list import SeriesList


def lookup_series(name, year, identifiers, session):
    """Return name and identifiers from TVMaze, which knows the TheTVDB id as well, or None if not found."""
    try:
        series_lookup = plugin.get('api_tvmaze', 'series_list').series_lookup
    except DependencyError:
        return None
    ids = {key: identifiers[key] for key in ('tvmaze_id', 'tvdb_id') if key in identifiers}
    try:
        series = series_lookup(
            title=f'{name} ({year})' if year else name, session=session, only_cached=False, **ids
        )
    except LookupError:
        return None
    # TVMaze ignores the year when searching by name, do not accept a different series
    if year and not ids and series.year != year:
        return None
    found = {'tvmaze_id': series.tvmaze_id, 'tvdb_id': series.tvdb_id}
    return series.name, {key: value for key, value in found.items() if value}


def identifier_type(identifier):
    name, _, value = identifier.partition('=')
    if not value:
        raise ArgumentTypeError(
            f'Received identifier in wrong format: {identifier}, '
            'should be in keyword format like `tvdb_id=1234567`'
        )
    if name not in db.supported_ids():
        raise ArgumentTypeError(
            f'Received unsupported identifier {identifier}. '
            f'Should be one of {", ".join(db.supported_ids())}'
        )
    # Most of the identifiers are integers, retain values that would not survive the conversion
    if value.isdecimal() and str(int(value)) == value:
        value = int(value)
    return name, value


def begin_type(begin):
    try:
        parse_episode_identifier(begin, identify_season=True)
    except ValueError as e:
        raise ArgumentTypeError(str(e))
    return db.normalize_begin(begin)


def do_cli(manager, options):
    """Handle series-list subcommand."""
    if options.list_action == 'all':
        series_list_lists(options)
    elif options.list_action == 'list':
        series_list_list(options)
    elif options.list_action == 'add':
        series_list_add(options)
    elif options.list_action == 'del':
        series_list_del(options)
    elif options.list_action == 'purge':
        series_list_purge(options)


def get_list(options, session):
    series_list = db.get_list_by_name(options.list_name, session)
    if not series_list:
        console(f'Could not find series list with name {options.list_name}')
    return series_list


def series_list_lists(options):
    """Show all series lists."""
    table = TerminalTable('#', 'List Name', table_type=options.table_type)
    with Session() as session:
        for series_list in session.query(db.SeriesListList):
            table.add_row(str(series_list.id), series_list.name)
    console(table)


def series_list_list(options):
    """Show series in a list."""
    with Session() as session:
        series_list = get_list(options, session)
        if not series_list:
            return
        all_series = sorted(series_list.series, key=lambda s: s.added, reverse=True)
        # Only show identifiers that are actually used
        id_names = [name for name in db.supported_ids() if any(name in s.ids for s in all_series)]
        table = TerminalTable(
            '#',
            'Series Name',
            'Series year',
            'Begin',
            *id_names,
            table_type=options.table_type,
            title=f'{len(all_series)} Series in series list: `{options.list_name}`',
        )
        for series in all_series:
            table.add_row(
                str(series.id),
                series.title,
                str(series.year or ''),
                series.begin or '',
                *(str(series.ids.get(name, '')) for name in id_names),
            )
    console(table)


def series_list_add(options):
    name, year = db.get_name_and_year({'series_name': options.series_title})
    identifiers = dict(options.identifiers or [])

    console(f'Trying to lookup series: `{options.series_title}`')
    with Session() as session:
        found = lookup_series(name, year, identifiers, session)
    if found:
        name, found_identifiers = found
        # Explicitly given identifiers take precedence
        identifiers = {**found_identifiers, **identifiers}
    else:
        console('Series lookup failed, using the title as given')

    entry = Entry(title=name, url='', series_name=name, **identifiers)
    if year:
        entry['series_year'] = year
    series_list = SeriesList(options.list_name)
    if entry in series_list:
        console(f'Series {name} already exists in list {options.list_name}, updating')
    series_list.add(entry)
    if options.begin:
        with Session() as session:
            list_id = db.get_list_by_name(options.list_name, session).id
            db.find_series(list_id, entry, session).begin = options.begin
        console(f'begin: {options.begin}')
    for key, value in identifiers.items():
        console(f'{key}: {value}')
    console(f'Successfully added series {name} to series list {options.list_name}')


def series_list_del(options):
    with Session() as session:
        series_list = get_list(options, session)
        if not series_list:
            return
        series = None
        if options.series.isdecimal():
            series = next((s for s in series_list.series if s.id == int(options.series)), None)
        # Name of the series may be a number as well
        if not series:
            series = db.find_series(series_list.id, {'series_name': options.series}, session)
        if not series:
            console(f'Could not find series {options.series} in list {options.list_name}')
            return
        console(f'Removing series {series.title} from list {options.list_name}')
        session.delete(series)


def series_list_purge(options):
    with Session() as session:
        series_list = get_list(options, session)
        if not series_list:
            return
        console(f'Deleting list {options.list_name}')
        session.delete(series_list)


@event('options.register')
def register_parser_arguments():
    # Common option to be used in multiple subparsers
    series_parser = ArgumentParser(add_help=False)
    series_parser.add_argument(
        'series_title', metavar='<SERIES TITLE>', help='Title of the series'
    )

    name_or_id_parser = ArgumentParser(add_help=False)
    name_or_id_parser.add_argument(
        'series', metavar='<NAME or ID>', help='Title or ID of the series'
    )

    identifiers_parser = ArgumentParser(add_help=False)
    identifiers_parser.add_argument(
        '-i',
        '--identifiers',
        metavar='<identifiers>',
        nargs='+',
        type=identifier_type,
        help='Can be a string or a list of string with the format tvdb_id=XXX, tvmaze_id=XXX, etc',
    )
    begin_parser = ArgumentParser(add_help=False)
    begin_parser.add_argument(
        '-b',
        '--begin',
        metavar='<begin>',
        type=begin_type,
        help='First episode or season to get, in the format of SxxEyy, Sxx, yyyy-mm-dd or an episode number. '
        'Applied when a task using the list with configure_series is run',
    )
    list_name_parser = ArgumentParser(add_help=False)
    list_name_parser.add_argument(
        'list_name',
        nargs='?',
        metavar='<LIST NAME>',
        default='series',
        help="Name of series list to operate on (Default is 'series')",
    )
    # Register subcommand
    parser = options.register_command('series-list', do_cli, help='View and manage series lists')
    # Set up our subparsers
    subparsers = parser.add_subparsers(title='actions', metavar='<action>', dest='list_action')
    subparsers.add_parser('all', parents=[table_parser], help='Shows all existing series lists')
    subparsers.add_parser(
        'list', parents=[list_name_parser, table_parser], help='List series from a list'
    )
    subparsers.add_parser(
        'add',
        parents=[list_name_parser, series_parser, identifiers_parser, begin_parser],
        help='Add a series to a list, or update one that is already there',
    )
    subparsers.add_parser(
        'del',
        parents=[list_name_parser, name_or_id_parser],
        help='Remove a series from a list using its title or ID',
    )
    subparsers.add_parser(
        'purge',
        parents=[list_name_parser],
        help='Removes an entire list with all of its series. Use this with caution',
    )
