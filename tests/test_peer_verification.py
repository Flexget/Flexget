"""Check that plugins verify the identity of the servers they connect to."""

import socket
import ssl
import sys
import threading
from types import ModuleType
from unittest.mock import MagicMock

import pytest

from flexget.components.notify.notifiers.mqtt import MQTTNotifier
from flexget.plugin import PluginWarning
from flexget.plugins.operate.free_space import get_free_space
from flexget.task import TaskAbort


@pytest.mark.require_optional_deps
class TestFreeSpaceHostKey:
    @pytest.fixture
    def server_key(self):
        import paramiko

        return paramiko.RSAKey.generate(2048)

    @pytest.fixture
    def connect(self, server_key, tmp_path, monkeypatch):
        """Run `get_free_space` against a local ssh server which reports 5000 MB of free space."""
        import paramiko

        class Server(paramiko.ServerInterface):
            def check_auth_publickey(self, username, key):
                return paramiko.AUTH_SUCCESSFUL

            def get_allowed_auths(self, username):
                return 'publickey'

            def check_channel_request(self, kind, chanid):
                return paramiko.OPEN_SUCCEEDED

            def check_channel_exec_request(self, channel, command):
                def reply():
                    channel.sendall(b'5000000\n')
                    channel.send_exit_status(0)
                    channel.close()

                threading.Timer(0.1, reply).start()
                return True

        monkeypatch.setenv('HOME', str(tmp_path))
        monkeypatch.setenv('USERPROFILE', str(tmp_path))
        (tmp_path / '.ssh').mkdir()
        client_key = tmp_path / 'client_key'
        paramiko.RSAKey.generate(2048).write_private_key_file(str(client_key))

        listener = socket.create_server(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        transports = []

        def serve():
            transport = paramiko.Transport(listener.accept()[0])
            transports.append(transport)
            transport.add_server_key(server_key)
            transport.start_server(event=threading.Event(), server=Server())

        threading.Thread(target=serve, daemon=True).start()

        def _connect(known_hosts_key=None, **config):
            if known_hosts_key:
                line = f'[127.0.0.1]:{port} ssh-rsa {known_hosts_key.get_base64()}\n'
                (tmp_path / '.ssh' / 'known_hosts').write_text(line, encoding='utf-8')
            task = MagicMock()
            task.abort.side_effect = TaskAbort('aborted')
            config = {
                'host': '127.0.0.1',
                'port': port,
                'user': 'user',
                'ssh_key_filepath': str(client_key),
                'path': '/',
                'allotment': -1,
                **config,
            }
            return get_free_space(config, task)

        yield _connect
        for transport in transports:
            transport.close()
        listener.close()

    @staticmethod
    def host_key(key):
        return {'key_type': 'ssh-rsa', 'public_key': key.get_base64()}

    def test_unknown_host_is_rejected(self, connect):
        with pytest.raises(TaskAbort):
            connect()

    def test_known_hosts(self, connect, server_key):
        assert connect(known_hosts_key=server_key) == 5000

    def test_configured_host_key(self, connect, server_key):
        assert connect(host_key=self.host_key(server_key)) == 5000

    def test_wrong_host_key_is_rejected(self, connect, server_key):
        import paramiko

        # The configured key is authoritative, even if known_hosts would accept the server
        wrong_key = paramiko.RSAKey.generate(2048)
        with pytest.raises(TaskAbort):
            connect(known_hosts_key=server_key, host_key=self.host_key(wrong_key))


class TestMQTTBrokerCert:
    @pytest.fixture
    def client(self, monkeypatch):
        paho, paho_mqtt, paho_client = (
            ModuleType(name) for name in ('paho', 'paho.mqtt', 'paho.mqtt.client')
        )
        paho.mqtt = paho_mqtt
        paho_mqtt.client = paho_client
        paho_client.MQTTv31 = 3
        paho_client.MQTTv311 = 4
        paho_client.Client = MagicMock()
        for module in (paho, paho_mqtt, paho_client):
            monkeypatch.setitem(sys.modules, module.__name__, module)
        return paho_client.Client.return_value

    @pytest.mark.parametrize(
        ('config', 'cert_reqs'),
        [
            ({'encrypted_communication': True}, ssl.CERT_REQUIRED),
            (
                {'encrypted_communication': True, 'certificates': {'broker_ca_cert': 'ca.crt'}},
                ssl.CERT_REQUIRED,
            ),
            ({'certificates': {'client_cert': 'client.crt'}}, ssl.CERT_REQUIRED),
            (
                {
                    'encrypted_communication': True,
                    'certificates': {'validate_broker_cert': False},
                },
                ssl.CERT_NONE,
            ),
        ],
    )
    def test_broker_cert_validation(self, client, config, cert_reqs):
        certs = config.get('certificates', {})
        MQTTNotifier().notify('title', 'message', {'broker_transport': 'tcp', **config})
        client.tls_set.assert_called_once_with(
            ca_certs=certs.get('broker_ca_cert'),
            certfile=certs.get('client_cert'),
            keyfile=None,
            cert_reqs=cert_reqs,
            tls_version=None,
        )
        client.tls_insecure_set.assert_not_called()

    def test_no_tls_by_default(self, client):
        MQTTNotifier().notify('title', 'message', {'broker_transport': 'tcp'})
        client.tls_set.assert_not_called()

    def test_credentials_are_set(self, client):
        config = {'broker_transport': 'tcp', 'username': 'user', 'password': 'pass'}
        MQTTNotifier().notify('title', 'message', config)
        client.username_pw_set.assert_called_once_with('user', 'pass')

    def test_python_without_tls_version_constants(self, client, monkeypatch):
        for name in ('PROTOCOL_TLSv1', 'PROTOCOL_TLSv1_1', 'PROTOCOL_TLSv1_2'):
            monkeypatch.delattr(ssl, name, raising=False)
        config = {'broker_transport': 'tcp', 'encrypted_communication': True}
        MQTTNotifier().notify('title', 'message', config)
        assert client.tls_set.call_args.kwargs['tls_version'] is None

        config['certificates'] = {'tls_version': 'tlsv1.2'}
        with pytest.raises(PluginWarning):
            MQTTNotifier().notify('title', 'message', config)

    @pytest.mark.skipif(not hasattr(ssl, 'PROTOCOL_TLSv1_2'), reason='Not supported by Python')
    def test_configured_tls_version(self, client):
        config = {'broker_transport': 'tcp', 'certificates': {'tls_version': 'tlsv1.2'}}
        MQTTNotifier().notify('title', 'message', config)
        assert client.tls_set.call_args.kwargs['tls_version'] == ssl.PROTOCOL_TLSv1_2
