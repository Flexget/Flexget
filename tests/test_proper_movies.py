import pytest
from jinja2 import Template

from flexget.db_schema import PluginSchema, get_version
from flexget.manager import Session
from flexget.plugins.filter import proper_movies
from flexget.plugins.filter.proper_movies import ProperMovie


class TestProperMovies:
    _config = """
        templates:
          global:
            seen_movies: strict
            accept_all: yes
            proper_movies: yes
            parsing:
              series: {{parser}}
              movie: {{parser}}
        tasks:
          test1:
            mock:
              - {title: 'Movie.Name.2011.720p-FlexGet', imdb_id: 'tt12345678'}

          test2:
            mock:
              - {title: 'Movie.Name.2011.720p-FooBar', imdb_id: 'tt12345678'}

          test3:
            mock:
              - {title: 'Movie.Name.2011.PROPER.DVDRip-AsdfAsdf', imdb_id: 'tt12345678'}


          test4:
            mock:
              - {title: 'Movie.Name.2011.PROPER.720p-FlexGet', imdb_id: 'tt12345678'}
    """

    @pytest.fixture(scope='class', params=['internal', 'guessit'], ids=['internal', 'guessit'])
    @classmethod
    def config(cls, request):
        """Override and parametrize default config fixture."""
        return Template(cls._config).render({'parser': request.param})

    def test_proper_movies(self, execute_task):
        # first occurrence
        task = execute_task('test1')
        assert task.find_entry('accepted', title='Movie.Name.2011.720p-FlexGet')

        # duplicate movie
        task = execute_task('test2')
        assert task.find_entry('rejected', title='Movie.Name.2011.720p-FooBar')

        # proper with wrong quality
        task = execute_task('test3')
        assert task.find_entry('rejected', title='Movie.Name.2011.PROPER.DVDRip-AsdfAsdf')

        # proper version of same quality
        task = execute_task('test4')
        assert task.find_entry('accepted', title='Movie.Name.2011.PROPER.720p-FlexGet')


class TestProperMoviesUpgrade:
    config = 'tasks: {}'

    def test_reparses_inflated_proper_count(self, manager):
        title = 'Foo.Bar.2026.ASDF.WEBDL.1080p.x264-FlexGet'
        with Session() as session:
            # pre-fix internal parser counted every word after the year
            session.add(ProperMovie(title=title, imdb_id='tt1', quality='1080p', proper_count=5))
            session.add(
                ProperMovie(title='Movie.2010.PROPER.720p-GRP', imdb_id='tt2', proper_count=5)
            )
            # simulate a database from before proper_movies had a schema version
            session.query(PluginSchema).filter(PluginSchema.plugin == 'proper_movies').delete()

        proper_movies.upgrade(manager)

        with Session() as session:
            assert get_version('proper_movies', session=session) == 0
            counts = dict(session.query(ProperMovie.imdb_id, ProperMovie.proper_count))
        assert counts == {'tt1': 0, 'tt2': 1}
