from io import StringIO
from types import SimpleNamespace

import pytest

from flexget.components.series import db
from flexget.components.series.series_list.series_list import SeriesList
from flexget.entry import Entry
from flexget.manager import Session
from flexget.options import get_parser
from flexget.terminal import capture_console


class TestSeriesListTasks:
    config = """
        templates:
          global:
            disable: [seen]

        tasks:
          list_get:
            series_list: test_list

          list_add:
            mock:
              - {title: 'New.Series.S01E01'}
              - {title: 'Other.Series.S01E01'}
            accept_all: yes
            list_add:
              - series_list: test_list

          list_add_identifiers:
            mock:
              - {title: 'Castle (2009)', tvdb_id: 83462, fake_id_name: '123abc'}
            accept_all: yes
            list_add:
              - series_list: test_list

          list_match_remove:
            mock: &releases
              - {title: 'New.Series.S01E10.720p.BluRay.x264-Group'}
              - {title: 'Other.Series.S01E01'}
              - {title: 'Cool.Show.S01E01'}
            list_match:
              from:
                - series_list: test_list

          list_match_keep:
            mock: *releases
            list_match:
              from:
                - series_list: test_list
              remove_on_match: no

          list_match_reject:
            mock: *releases
            list_match:
              from:
                - series_list: test_list
              action: reject

          list_remove:
            mock:
              - {title: 'New.Series.S01E01'}
            accept_all: yes
            list_remove:
              - series_list: test_list

          configure_series:
            configure_series:
              from:
                series_list: test_list
            mock:
              - {title: 'Castle.2009.S01E01.720p'}
              - {title: 'New.Series.S01E01.720p'}
              - {title: 'Cool.Show.S01E01.720p'}
    """

    def test_list_add(self, execute_task):
        execute_task('list_add')
        # Adding again must not create duplicates
        execute_task('list_add')
        task = execute_task('list_get')
        assert {e['title'] for e in task.entries} == {'New Series', 'Other Series'}

    def test_identifiers_and_year(self, execute_task):
        execute_task('list_add_identifiers')
        entry = execute_task('list_get').entries[0]
        assert entry['title'] == 'Castle (2009)'
        assert entry['series_name'] == 'Castle (2009)'
        assert entry['series_year'] == 2009
        assert entry['tvdb_id'] == 83462
        assert 'fake_id_name' not in entry

    @pytest.mark.parametrize(
        ('task_name', 'accepted', 'rejected', 'remaining'),
        [
            ('list_match_remove', 2, 0, 0),
            ('list_match_keep', 2, 0, 2),
            ('list_match_reject', 0, 2, 2),
            ('list_remove', 1, 0, 1),
        ],
    )
    def test_match_and_remove(self, execute_task, task_name, accepted, rejected, remaining):
        execute_task('list_add')
        task = execute_task(task_name)
        assert len(task.accepted) == accepted
        assert len(task.rejected) == rejected
        assert len(execute_task('list_get').entries) == remaining

    def test_configure_series(self, execute_task):
        execute_task('list_add')
        execute_task('list_add_identifiers')
        task = execute_task('configure_series')
        assert {e['title'] for e in task.accepted} == {
            'Castle.2009.S01E01.720p',
            'New.Series.S01E01.720p',
        }
        assert task.find_entry('accepted', title='Castle.2009.S01E01.720p')['tvdb_id'] == 83462

    def test_configure_series_begin(self, execute_task):
        execute_task('list_add_identifiers')
        with Session() as session:
            db.set_series_begin(session.query(db.Series).one(), 'S02')
        task = execute_task('configure_series')
        assert task.find_entry('rejected', title='Castle.2009.S01E01.720p')
        # Task follows the same series that is on the list
        with Session() as session:
            series = session.query(db.Series).one()
            assert series.begin.identifier == 'S02E01'
            assert [t.name for t in series.in_tasks] == ['configure_series']
            assert len(series.list_memberships) == 1

    def test_adding_followed_series(self, execute_task):
        with Session() as session:
            series = db.Series()
            series.name = 'castle 2009'
            session.add(series)
        execute_task('list_add_identifiers')
        with Session() as session:
            assert session.query(db.Series).one().identifiers == {'tvdb_id': 83462}


class TestSeriesList:
    config = 'tasks: {}'

    @pytest.fixture
    def series_list(self, manager):
        return SeriesList('test')

    @pytest.mark.parametrize(
        ('stored', 'other', 'match'),
        [
            ({'title': 'Lucifer'}, {'title': 'x', 'series_name': 'lucifer'}, True),
            ({'title': 'Élite'}, {'title': 'Élite'}, True),
            ({'title': 'Castle (2009)'}, {'title': 'x', 'series_name': 'Castle 2009'}, True),
            ({'title': 'Castle (2009)'}, {'title': 'Castle', 'series_year': 2009}, True),
            ({'title': 'Castle (2009)'}, {'title': 'Castle (2010)'}, False),
            ({'title': 'Space 1999'}, {'title': 'x', 'series_name': 'Space 1999'}, True),
            ({'title': 'Lucifer'}, {'title': 'Lucifer Rising'}, False),
            ({'title': 'Lucifer'}, {'title': 'Lucifer.S01E01.720p'}, True),
            ({'title': 'Castle (2009)'}, {'title': 'Castle.2009.S01E01.720p'}, True),
            ({'title': '9-1-1'}, {'title': '9-1-1'}, True),
            ({'title': 'a', 'tvdb_id': 1}, {'title': 'b', 'tvdb_id': '1'}, True),
            ({'title': 'a', 'tvdb_id': '1'}, {'title': 'b', 'tvdb_id': 1}, True),
            ({'title': 'a', 'tvdb_id': 1}, {'title': 'b', 'tvdb_id': 11}, False),
            ({'title': 'a', 'tvdb_id': 1}, {'title': 'b', 'tvmaze_id': 1}, False),
        ],
    )
    def test_matching(self, series_list, stored, other, match):
        series_list.add(Entry(url='', **stored))
        other = Entry(url='', **other)
        assert (other in series_list) is match
        assert (series_list.get(other) is not None) is match
        assert other not in SeriesList('another list')
        series_list.discard(other)
        assert len(series_list) == (0 if match else 1)

    def test_number_in_name_is_not_a_year(self, series_list):
        series_list.add(Entry(title='Space 1999', url=''))
        assert [e['title'] for e in series_list] == ['Space 1999']

    def test_refresh_keeps_known_info(self, series_list):
        series_list.add(Entry(title='Castle (2009)', url='', tvdb_id=83462))
        series_list.add(Entry(title='x', url='', series_name='Castle 2009', tvmaze_id=7))
        (entry,) = series_list
        assert entry['title'] == 'Castle (2009)'
        assert entry['tvdb_id'] == 83462
        assert entry['tvmaze_id'] == 7

    def test_series_is_shared_between_lists(self, series_list):
        other_list = SeriesList('other')
        for list_ in (series_list, other_list):
            list_.add(Entry(title='Castle (2009)', url='', tvdb_id=83462))
        with Session() as session:
            assert session.query(db.Series).count() == 1
        series_list.discard(Entry(title='Castle (2009)', url=''))
        assert len(series_list) == 0
        assert len(other_list) == 1

    def test_identifier_types(self, series_list):
        series_list.add(Entry(title='a', url='', tvdb_id='83462', emby_series_id='0123'))
        (entry,) = series_list
        assert (entry['tvdb_id'], entry['emby_series_id']) == (83462, '0123')

    def test_removing_series(self, series_list):
        series_list.add(Entry(title='Castle', url='', tvdb_id=83462))
        db.remove_series('Castle')
        assert len(series_list) == 0
        with Session() as session:
            assert session.query(db.SeriesIdentifier).count() == 0

    def test_database_cleanup(self, manager, series_list):
        for title in ('Castle', 'Lost'):
            series_list.add(Entry(title=title, url='', tvdb_id=1 if title == 'Lost' else 2))
        series_list.discard(Entry(title='Lost', url=''))
        with Session() as session:
            db.db_cleanup(manager, session)
        with Session() as session:
            assert [s.name for s in session.query(db.Series)] == ['Castle']
            assert [i.value for i in session.query(db.SeriesIdentifier)] == [2]


class TestSeriesListCLI:
    config = 'tasks: {}'

    @pytest.fixture
    def shows(self, monkeypatch):
        """Return a dict to fill with shows that can be found from TVMaze by name."""
        shows = {}

        def series_lookup(title, **kwargs):
            return shows[title.split(' (')[0].lower()]

        monkeypatch.setattr(
            'flexget.components.tvmaze.api_tvmaze.APITVMaze.series_lookup',
            staticmethod(series_lookup),
        )
        return shows

    @pytest.fixture
    def cli(self, manager, shows):
        def cli(*args):
            buffer = StringIO()
            with capture_console(buffer):
                manager.handle_cli(get_parser().parse_args(['series-list', *args]))
            return buffer.getvalue()

        return cli

    def test_add_with_lookup(self, cli, shows):
        shows['castle'] = SimpleNamespace(name='Castle', year=2009, tvmaze_id=7, tvdb_id=83462)
        assert 'Successfully added' in cli('add', 'castle (2009)')
        assert 'already exists' in cli('add', 'castle (2009)', '-i', 'trakt_show_id=5')
        (entry,) = SeriesList('series')
        assert entry['title'] == 'Castle (2009)'
        assert (entry['tvmaze_id'], entry['tvdb_id'], entry['trakt_show_id']) == (7, 83462, 5)
        output = cli('list', '--porcelain')
        assert 'Castle' in output
        assert '83462' in output

    def test_add_without_match(self, cli, shows):
        shows['castle'] = SimpleNamespace(name='Castle', year=2009, tvmaze_id=7, tvdb_id=83462)
        # The show found is from a different year
        assert 'lookup failed' in cli('add', 'mine', 'Castle (1983)')
        assert 'lookup failed' in cli('add', 'mine', 'Castle (1984)')
        assert 'lookup failed' in cli('add', 'mine', 'Unknown')
        assert [e['title'] for e in SeriesList('mine')] == [
            'Castle (1983)',
            'Castle (1984)',
            'Unknown',
        ]

    @pytest.mark.parametrize('identifier', ['bla=1', 'tvdb_id', 'tvdb_id='])
    def test_invalid_identifier(self, cli, identifier):
        with pytest.raises(SystemExit):
            cli('add', 'mine', 'Castle', '-i', identifier)

    def test_begin(self, cli):
        cli('add', 'mine', 'Castle (2009)', '--begin', 's04e01')
        assert 'S04E01' in cli('list', 'mine', '--porcelain')
        # Kept when updating the series without begin
        for args, begin in (([], 'S04E01'), (['-b', 'S05'], 'S05E01')):
            cli('add', 'mine', 'castle (2009)', *args)
            with Session() as session:
                assert session.query(db.Series).one().begin.identifier == begin
        with pytest.raises(SystemExit):
            cli('add', 'mine', 'Castle', '--begin', 'bla')

    def test_similar(self, cli):
        cli('add', 'mine', 'Castle')
        assert '`Castle` is already in the database' in cli('add', 'mine', 'Castle (2009)')
        assert 'Note' not in cli('add', 'mine', 'Castle (2009)')

    def test_del_and_purge(self, cli):
        for title in ('First', '24', 'Last'):  # ids 1, 2 and 3
            cli('add', title)
        cli('del', '1')
        cli('del', '24')
        assert 'Could not find' in cli('del', 'nope')
        assert [e['title'] for e in SeriesList('series')] == ['Last']
        assert 'series' in cli('all', '--porcelain')
        cli('purge')
        for action in (['list'], ['purge'], ['del', 'series', 'Last']):
            assert 'Could not find series list' in cli(*action)
