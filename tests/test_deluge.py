import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

from flexget.plugins.clients.deluge import DelugePlugin


def test_deluge_preserves_protocol_detection():
    """FlexGet must not override deluge-client's protocol detection."""
    config = {
        'host': 'deluge.example.com',
        'port': 58846,
        'username': 'testuser',
        'password': 'testpassword',
    }

    mock_client_class = MagicMock()
    mock_client = mock_client_class.return_value
    detect_deluge_version = MagicMock()
    mock_client._detect_deluge_version = detect_deluge_version
    mock_module = ModuleType('deluge_client')
    mock_module.DelugeRPCClient = mock_client_class

    with patch.dict(sys.modules, {'deluge_client': mock_module}):
        client = DelugePlugin().setup_client(config)

    mock_client_class.assert_called_once_with(
        'deluge.example.com',
        58846,
        'testuser',
        'testpassword',
        decode_utf8=True,
    )

    assert client is mock_client
    assert client._detect_deluge_version is detect_deluge_version
