import json

import pytest

from flexget.utils.template import RenderError, render

# Valid as a file name on all platforms, creates a directory in the working directory when executed
PAYLOAD = "{{ cycler.__init__.__globals__.os.mkdir('marker') }}"


class TestTemplateInjection:
    """Text from outside (file names, titles) must never be able to execute code."""

    _config = """
      templates:
        global:
          accept_all: yes
          mock:
            - {title: TITLE, location: SRC}
      tasks:
        move:
          move: {to: DST, unpack_safety: no}
        copy:
          copy: {to: DST, unpack_safety: no}
        symlink:
          symlink: {to: DST, link_type: hard}
        double_render:
          set: {move_to: 'DST/{{title}}'}
          move: {unpack_safety: no}
        parameterize:
          template: no_global
          parameterize:
            using:
              mock:
                - {title: TITLE}
            plugin:
              html:
                url: 'http://127.0.0.1:9/{{title}}'
                increment: {from: 0, to: 1}
    """

    @pytest.fixture
    def config(self, tmp_path, monkeypatch):
        self.marker = tmp_path / 'marker'
        monkeypatch.chdir(tmp_path)
        self.src = tmp_path / f'{PAYLOAD}.mkv'
        self.src.write_text('x')
        self.dst = tmp_path / 'dst'
        return (
            self._config
            .replace('TITLE', json.dumps(PAYLOAD))
            .replace('SRC', json.dumps(str(self.src)))
            .replace('DST', self.dst.as_posix())
        )

    @pytest.mark.parametrize('task_name', ['move', 'copy', 'symlink'])
    def test_file_name_is_not_a_template(self, execute_task, task_name):
        execute_task(task_name)
        assert not self.marker.exists()
        # The braces are kept as is
        assert ['{{' in p.name for p in self.dst.iterdir()] == [True]

    def test_double_render(self, execute_task):
        execute_task('double_render')
        assert not self.marker.exists()
        assert self.src.exists()

    def test_parameterize_html(self, execute_task):
        execute_task('parameterize')
        assert not self.marker.exists()

    def test_path_methods(self, execute_task):
        context = {'location': self.src}
        assert render('{{ location.resolve().exists() }}', context) == 'True'
        for expr in ('read_text()', 'unlink()', 'parent.iterdir()|list'):
            with pytest.raises(RenderError):
                render('{{ location.' + expr + ' }}', context)
        assert self.src.exists()
