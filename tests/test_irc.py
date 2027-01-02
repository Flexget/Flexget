from flexget.components.irc.irc import IRCConnection


def test_tracker_file_without_extension(tmp_path):
    """A local tracker file is found when the extension is left out of the config."""
    (tmp_path / 'test.tracker').write_text('<trackerinfo/>')
    tracker = IRCConnection.retrieve_tracker_config(str(tmp_path / 'test'))
    assert tracker.tag == 'trackerinfo'
