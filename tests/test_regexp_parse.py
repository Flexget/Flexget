import pytest


class TestRegexpParse:
    config = """
        tasks:
          size_not_used:
            regexp_parse: &base
              source: ~/releases.txt
              sections:
                - {regexp: 'Name:.*?(?=---)', flags: 'DOTALL'}
              keys: &keys
                title:
                  regexps:
                    - {regexp: '(?<=Name: ).*'}
                url:
                  regexps:
                    - {regexp: '(?<=Link: ).*'}
          size_required:
            regexp_parse:
              <<: *base
              keys:
                <<: *keys
                release_size:
                  regexps:
                    - {regexp: '(?<=Size: ).*'}
                  required: yes
    """

    @pytest.fixture(autouse=True)
    def source(self, tmp_path, monkeypatch):
        """Create the source in a temporary home directory, before the config is validated."""
        monkeypatch.setenv('HOME', str(tmp_path))
        monkeypatch.setenv('USERPROFILE', str(tmp_path))
        (tmp_path / 'releases.txt').write_text(
            'Name: first\nLink: http://localhost/1\nSize: 700 MB\n---\n'
            'Name: second\nLink: http://localhost/2\n---\n'
        )

    def test_required_does_not_affect_other_tasks(self, execute_task):
        task = execute_task('size_required')
        assert [e['title'] for e in task.all_entries] == ['first']

        task = execute_task('size_not_used')
        assert [e['title'] for e in task.all_entries] == ['first', 'second']
