import filecmp
import os
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.update_changelog import MDChangeSet, update_changelog


@pytest.mark.parametrize(
    'n',
    [
        1,
        2,
    ],
)
def test_update_changelog(tmp_path, n):
    shutil.copy(Path(__file__).parent / 'update_changelog' / f'test_{n}/ChangeLog.md', tmp_path)
    ZipFile(Path(__file__).parent / 'update_changelog' / f'test_{n}' / 'repo.zip').extractall(
        tmp_path
    )
    os.chdir(tmp_path)
    update_changelog(Path('ChangeLog.md'))
    assert filecmp.cmp(
        'ChangeLog.md',
        Path(__file__).parent / 'update_changelog' / f'test_{n}' / 'new_ChangeLog.md',
    )


def test_new_entries_join_existing_section():
    lines = [
        '## 1.0.0.dev (unreleased)\n',
        '\n',
        '### Fixed\n',
        '\n',
        '- one\n',
        '\n',
        '### Fixed\n',
        '\n',
        '- two\n',
        '\n',
    ]
    changes = MDChangeSet.from_md_lines(lines)
    changes.parse_message('[fix] three')
    changes.parse_message('[fix] four')
    changes.parse_message('Merge pull request #1 from a/b\n\n[fix] three')
    changes.parse_message('[fix] one')
    changes.parse_message('[add] five')
    changes.parse_message('[add] six')
    assert ''.join(changes.to_md_lines()) == (
        '## 1.0.0.dev (unreleased)\n\n'
        '### Fixed\n\n- four\n- three\n- one\n- two\n\n'
        '### Added\n\n- six\n- five\n'
    )
