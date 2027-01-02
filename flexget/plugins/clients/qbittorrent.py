from pathlib import Path

import pendulum
from loguru import logger
from requests import Session
from requests.exceptions import RequestException

from flexget import plugin
from flexget.entry import Entry
from flexget.event import event
from flexget.utils.template import RenderError
from flexget.utils.tools import parse_timedelta

logger = logger.bind(name='qbittorrent')


class OutputQBitTorrent:
    """The QBitTorrent plugin.

    Example::

        qbittorrent:
          username: <USERNAME> (default: (none))
          password: <PASSWORD> (default: (none))
          api_key: <API_KEY> (default: (none), qBittorrent 5.2+, replaces username/password)
          host: <HOSTNAME> (default: localhost)
          port: <PORT> (default: 8080)
          use_ssl: <SSL> (default: False)
          verify_cert: <VERIFY> (default: True)
          action: <ACTION> (default: add)
          path: <OUTPUT_DIR> (default: (none))
          incomplete_path: <INCOMPLETE_OUTPUT_DIR> (default: (none))
          label: <LABEL> (default: (none))
          tags: <TAGS> (default: (none))
          maxupspeed: <torrent upload speed limit> (default: 0)
          maxdownspeed: <torrent download speed limit> (default: 0)
          add_paused: <ADD_PAUSED> (default: False)
          ratio_limit: <RATIO_LIMIT> (default: -2)
          seeding_time_limit: <SEEDING_TIME_LIMIT> (default: -1)
          inactive_seeding_time_limit: <INACTIVE_SEEDING_TIME_LIMIT>

    The `action` option selects what to do with each accepted entry. It is `add` by default,
    which adds the entry to qBittorrent. Any other value controls a torrent that is already
    loaded in qBittorrent instead, matched by the entry's `torrent_info_hash` field (provided
    for example by the `from_qbittorrent` input plugin or by magnet urls):

    * `pause`: pause the torrent
    * `resume`: resume the torrent
    * `recheck`: force a hash recheck
    * `reannounce`: force a tracker reannounce
    * `remove`: remove the torrent, keep the downloaded data
    * `purge`: remove the torrent and delete the downloaded data

    Example::

        tasks:
          pause_seeded:
            from_qbittorrent:
              host: localhost
              port: 8080
              username: admin
              password: secret
            if:
              - "qbittorrent_ratio > 2": accept
            qbittorrent:
              action: pause
    """

    schema = {
        'anyOf': [
            {'type': 'boolean'},
            {
                'type': 'object',
                'properties': {
                    'username': {'type': 'string'},
                    'password': {'type': 'string'},
                    'api_key': {'type': 'string'},
                    'host': {'type': 'string'},
                    'port': {'type': 'integer'},
                    'use_ssl': {'type': 'boolean'},
                    'verify_cert': {'type': 'boolean'},
                    'action': {
                        'type': 'string',
                        'enum': [
                            'add',
                            'pause',
                            'resume',
                            'recheck',
                            'reannounce',
                            'remove',
                            'purge',
                        ],
                    },
                    'path': {'type': 'string'},
                    'incomplete_path': {'type': 'string'},
                    'label': {'type': 'string'},
                    'tags': {'type': 'array', 'items': {'type': 'string'}},
                    'maxupspeed': {'type': 'integer'},
                    'maxdownspeed': {'type': 'integer'},
                    'fail_html': {'type': 'boolean'},
                    'add_paused': {'type': 'boolean'},
                    'skip_check': {'type': 'boolean'},
                    'ratio_limit': {'type': 'number'},
                    'seeding_time_limit': {'type': 'string', 'format': 'interval'},
                    'inactive_seeding_time_limit': {'type': 'string', 'format': 'interval'},
                },
                'additionalProperties': False,
            },
        ]
    }

    ACTION_MESSAGES = {
        'pause': 'Paused {} in qBittorrent.',
        'resume': 'Resumed {} in qBittorrent.',
        'recheck': 'Started recheck of {} in qBittorrent.',
        'reannounce': 'Reannounced {} in qBittorrent.',
        'remove': 'Removed {} from qBittorrent.',
        'purge': 'Removed {} and its data from qBittorrent.',
    }

    def __init__(self):
        super().__init__()
        self.session = Session()
        self.api_url_login = None
        self.api_url_upload = None
        self.api_url_download = None
        self.api_url_info = None
        self.api_url_torrents = None
        self.url = None
        self.connected = False

    def _request(self, method, url, msg_on_fail=None, **kwargs):
        try:
            response = self.session.request(method, url, **kwargs)
            if response.ok:
                return True
            msg = msg_on_fail or f'Failure. URL: {url}, data: {kwargs}'
        except RequestException as e:
            msg = str(e)
        logger.error('Error when trying to send request to qBittorrent: {}', msg)
        return False

    def check_api_version(self, msg_on_fail, verify=True):
        try:
            url = self.url + '/api/v2/app/webapiVersion'
            response = self.session.request('get', url, verify=verify)
            if response.status_code != 404:
                self.api_url_login = '/api/v2/auth/login'
                self.api_url_upload = '/api/v2/torrents/add'
                self.api_url_download = '/api/v2/torrents/add'
                self.api_url_info = '/api/v2/torrents/info'
                self.api_url_torrents = '/api/v2/torrents'
                return response

            url = self.url + '/version/api'
            response = self.session.request('get', url, verify=verify)
            if response.status_code != 404:
                self.api_url_login = '/login'
                self.api_url_upload = '/command/upload'
                self.api_url_download = '/command/download'
                self.api_url_info = '/query/torrents'
                # Torrent control actions are only available in the Web API v2
                self.api_url_torrents = None
                return response

            msg = msg_on_fail or f'Failure. URL: {url}'
        except RequestException as e:
            msg = str(e)
        raise plugin.PluginError(f'Error when trying to send request to qBittorrent: {msg}')

    def connect(self, config):
        """Connect to qBittorrent Web UI.

        Username and password not necessary if 'Bypass authentication for localhost' is checked and host is 'localhost'.
        An API key (qBittorrent 5.2+) is used instead of username and password when set.
        """
        self.url = '{}://{}:{}'.format(
            'https' if config['use_ssl'] else 'http', config['host'], config['port']
        )
        if config.get('api_key'):
            self.session.headers['Authorization'] = f'Bearer {config["api_key"]}'
        response = self.check_api_version(
            'Check API version failed.', verify=config['verify_cert']
        )
        if config.get('api_key'):
            if response.status_code in (401, 403):
                raise plugin.PluginError(
                    'Authentication with API key failed (requires qBittorrent 5.2 or later).'
                )
        elif config.get('username') and config.get('password'):
            data = {'username': config['username'], 'password': config['password']}
            if not self._request(
                'post',
                self.url + self.api_url_login,
                data=data,
                msg_on_fail='Authentication failed.',
                verify=config['verify_cert'],
            ):
                raise plugin.PluginError('Not connected.')
        logger.debug('Successfully connected to qBittorrent')
        self.connected = True

    def get_torrents(self, hashes, verify_cert):
        """Return the qBittorrent info of the torrents matching `hashes`.

        Returns an empty list when none of the hashes are loaded, and `None` when the
        request could not be completed.
        """
        if not self.connected:
            raise plugin.PluginError('Not connected.')

        url = f'{self.url}{self.api_url_info}'
        params = {'hashes': '|'.join(hashes)}

        try:
            response = self.session.request('get', url, params=params, verify=verify_cert)
        except RequestException as e:
            logger.error('Error getting torrent info from qBittorrent: {}', e)
            return None

        if response.status_code != 200:
            logger.error(
                'Error getting torrent info, hash search returned {}', response.status_code
            )
            return None

        try:
            torrents = response.json()
        except ValueError:
            logger.error('Error getting torrent info, response is not valid JSON')
            return None

        if not isinstance(torrents, list):
            logger.error('Error getting torrent info, unexpected response: {}', torrents)
            return None

        return torrents

    def check_torrent_exists(self, hash_torrent, verify_cert):
        if not isinstance(hash_torrent, str):
            logger.error('Error getting torrent info, invalid hash {}', hash_torrent)
            return False

        hash_torrent = hash_torrent.lower()

        logger.debug('Checking if torrent with hash {!r} already in session.', hash_torrent)

        if self.get_torrents([hash_torrent], verify_cert):
            logger.warning('File with hash {} already in qbittorrent', hash_torrent)
            return True

        return False

    def torrent_action(self, action, hash_torrent, verify_cert):
        """Send a control command for a torrent to qBittorrent.

        :param action: one of `pause`, `resume`, `recheck`, `reannounce`, `remove`, `purge`
        :param hash_torrent: the info hash of the torrent to act on
        :param verify_cert: whether to verify the SSL certificate
        :returns: `True` when qBittorrent accepted the command
        """
        if not self.connected:
            raise plugin.PluginError('Not connected.')
        if not self.api_url_torrents:
            raise plugin.PluginError(
                'Torrent control actions require qBittorrent 4.1 or newer (Web API v2).'
            )

        data = {'hashes': hash_torrent}
        if action in ('remove', 'purge'):
            data['deleteFiles'] = 'true' if action == 'purge' else 'false'
            endpoints = ['delete']
        elif action == 'pause':
            # qBittorrent 5.0 renamed the pause/resume endpoints to stop/start
            endpoints = ['stop', 'pause']
        elif action == 'resume':
            endpoints = ['start', 'resume']
        else:
            endpoints = [action]

        for endpoint in endpoints:
            url = f'{self.url}{self.api_url_torrents}/{endpoint}'
            try:
                response = self.session.request('post', url, data=data, verify=verify_cert)
            except RequestException as e:
                logger.error('Error when trying to send request to qBittorrent: {}', e)
                return False
            if response.status_code == 404 and endpoint != endpoints[-1]:
                # This qBittorrent version does not know the endpoint, try the alternative
                logger.debug('qBittorrent does not support `{}`, trying next endpoint', endpoint)
                continue
            if response.ok:
                return True
            logger.error(
                'Error when trying to send request to qBittorrent: Failure. URL: {}, data: {}',
                url,
                data,
            )
            return False

        return False

    def add_torrent_file(self, entry, data, verify_cert):
        file_path = entry['file']
        if not self.connected:
            raise plugin.PluginError('Not connected.')

        multipart_data = {k: (None, v) for k, v in data.items()}
        with Path(file_path).open('rb') as f:
            multipart_data['torrents'] = f
            if not self._request(
                'post',
                self.url + self.api_url_upload,
                msg_on_fail='Failed to add file to qBittorrent',
                files=multipart_data,
                verify=verify_cert,
            ):
                entry.fail(f'Error adding file `{file_path}` to qBittorrent')
                return
        logger.debug('Added torrent file {} to qBittorrent', file_path)

    def add_torrent_url(self, entry, data, verify_cert):
        url = entry['url']
        if not self.connected:
            raise plugin.PluginError('Not connected.')

        data['urls'] = url
        multipart_data = {k: (None, v) for k, v in data.items()}
        if not self._request(
            'post',
            self.url + self.api_url_download,
            msg_on_fail=f'Failed to add url to qBittorrent: {url}',
            files=multipart_data,
            verify=verify_cert,
        ):
            entry.fail(f'Error adding url `{url}` to qBittorrent')
            return
        logger.debug('Added url {} to qBittorrent', url)

    @staticmethod
    def prepare_config(config):
        if isinstance(config, bool):
            config = {'enabled': config}
        config.setdefault('enabled', True)
        config.setdefault('host', 'localhost')
        config.setdefault('port', 8080)
        config.setdefault('use_ssl', False)
        config.setdefault('verify_cert', True)
        config.setdefault('action', 'add')
        config.setdefault('label', '')
        config.setdefault('tags', [])
        config.setdefault('maxupspeed', 0)
        config.setdefault('maxdownspeed', 0)
        config.setdefault('fail_html', True)
        return config

    def add_entries(self, task, config):
        for entry in task.accepted:
            form_data = {}
            try:
                save_path = entry.render(entry.get('path', config.get('path', '')))
                if save_path:
                    form_data['savepath'] = save_path
            except RenderError as e:
                logger.error('Error setting path for {}: {}', entry['title'], e)

            try:
                download_path = entry.render(
                    entry.get('incomplete_path', config.get('incomplete_path', ''))
                )
                if download_path:
                    form_data['downloadPath'] = download_path
            except RenderError as e:
                logger.error('Error setting incomplete_path for {}: {}', entry['title'], e)

            label = entry.render(entry.get('label', config.get('label', '')))
            if label:
                form_data['label'] = label  # qBittorrent v3.3.3-
                form_data['category'] = label  # qBittorrent v3.3.4+

            tags = entry.get('tags', []) + config.get('tags', [])
            if tags:
                try:
                    form_data['tags'] = entry.render(','.join(tags))
                except RenderError as e:
                    logger.error('Error rendering tags for {}: {}', entry['title'], e)
                    form_data['tags'] = ','.join(tags)

            add_paused = entry.get('add_paused', config.get('add_paused'))
            if add_paused:
                form_data['paused'] = 'true'  # qBittorrent v4.6.7-
                form_data['stopped'] = 'true'  # qBittorrent v5.0.0+

            skip_check = entry.get('skip_check', config.get('skip_check'))
            if skip_check:
                form_data['skip_checking'] = 'true'  # qBittorrent v5.2-
                form_data['seedMode'] = 'true'  # qBittorrent v5.3+

            maxupspeed = entry.get('maxupspeed', config.get('maxupspeed'))
            if maxupspeed:
                form_data['upLimit'] = maxupspeed * 1024

            maxdownspeed = entry.get('maxdownspeed', config.get('maxdownspeed'))
            if maxdownspeed:
                form_data['dlLimit'] = maxdownspeed * 1024

            ratio_limit = entry.get('ratio_limit', config.get('ratio_limit'))
            if ratio_limit:
                form_data['ratioLimit'] = str(ratio_limit)

            seeding_time_limit = entry.get('seeding_time_limit', config.get('seeding_time_limit'))
            if seeding_time_limit:
                form_data['seedingTimeLimit'] = int(
                    parse_timedelta(seeding_time_limit).total_seconds() / 60
                )

            if inactive_seeding_time_limit := entry.get(
                'inactive_seeding_time_limit', config.get('inactive_seeding_time_limit')
            ):
                form_data['inactiveSeedingTimeLimit'] = int(
                    parse_timedelta(inactive_seeding_time_limit).total_seconds() / 60
                )

            is_magnet = entry['url'].startswith('magnet:')

            if task.manager.options.test:
                logger.info('Test mode.')
                logger.info('Would add torrent to qBittorrent with:')
                if not is_magnet:
                    logger.info('File: {}', entry.get('file'))
                else:
                    logger.info('Url: {}', entry.get('url'))
                logger.info('Save path: {}', form_data.get('savepath'))
                logger.info('Download path: {}', form_data.get('downloadPath'))
                logger.info('Label: {}', form_data.get('label'))
                logger.info('Tags: {}', form_data.get('tags'))
                logger.info('Paused: {}', form_data.get('paused', 'false'))
                logger.info('Skip Hash Check: {}', form_data.get('skip_checking', 'false'))
                if maxupspeed:
                    logger.info('Upload Speed Limit: {}', form_data.get('upLimit'))
                if maxdownspeed:
                    logger.info('Download Speed Limit: {}', form_data.get('dlLimit'))
                logger.info('Ratio limit: {}', form_data.get('ratio_limit', -2))
                logger.info(
                    'Seeding time limit: {} minutes', form_data.get('seeding_time_limit', -1)
                )
                continue

            if self.check_torrent_exists(
                entry.get('torrent_info_hash'), config.get('verify_cert')
            ):
                continue

            if not is_magnet:
                if 'file' not in entry:
                    entry.fail('File missing?')
                    continue
                if not Path(entry['file']).exists():
                    tmp_path = task.manager.config_base / 'temp'
                    logger.debug('entry: {}', entry)
                    logger.debug('temp: {}', ', '.join(p.name for p in tmp_path.iterdir()))
                    entry.fail("Downloaded temp file '{}' doesn't exist!?".format(entry['file']))
                    continue
                self.add_torrent_file(entry, form_data, config['verify_cert'])
            else:
                self.add_torrent_url(entry, form_data, config['verify_cert'])

    @staticmethod
    def get_torrent_hash(entry):
        """Return the info hash of the torrent an entry refers to, if it is known."""
        for field in ('torrent_info_hash', 'torrent_info_hash_v2'):
            hash_torrent = entry.get(field)
            if hash_torrent:
                return hash_torrent.lower()
        return None

    def control_entries(self, task, config):
        """Perform the configured action on torrents already loaded in qBittorrent."""
        action = config['action']
        for entry in task.accepted:
            hash_torrent = self.get_torrent_hash(entry)
            if not hash_torrent:
                logger.warning(
                    'Cannot {} {}, because its torrent info hash is unknown. Use an input plugin '
                    'that provides `torrent_info_hash`, e.g. from_qbittorrent.',
                    action,
                    entry['title'],
                )
                continue

            if task.options.test:
                logger.info('Would {} {} in qBittorrent.', action, entry['title'])
                continue

            torrents = self.get_torrents([hash_torrent], config['verify_cert'])
            if torrents is None:
                entry.fail(f'Error getting torrent info for {entry["title"]} from qBittorrent')
                continue
            if not torrents:
                logger.warning(
                    'Cannot {} {}, because it is not loaded in qBittorrent.',
                    action,
                    entry['title'],
                )
                continue

            if not self.torrent_action(action, hash_torrent, config['verify_cert']):
                entry.fail(f'Failed to {action} {entry["title"]} in qBittorrent')
                continue

            logger.info(self.ACTION_MESSAGES[action], entry['title'])

    @plugin.priority(120)
    def on_task_download(self, task, config):
        """Call download plugin to generate torrent files to load into qBittorrent."""
        config = self.prepare_config(config)
        if not config['enabled']:
            return
        if 'download' not in task.config:
            download = plugin.get('download', self)
            if config['action'] == 'add':
                download.get_temp_files(task, handle_magnets=True, fail_html=config['fail_html'])
            else:
                # Only the torrents without a known info hash need to be downloaded, the
                # torrent plugin will then calculate their hash from the downloaded file.
                for entry in task.accepted:
                    if entry.get('torrent_info_hash'):
                        continue
                    download.get_temp_file(
                        task, entry, handle_magnets=True, fail_html=config['fail_html']
                    )

    @plugin.priority(135)
    def on_task_output(self, task, config):
        """Add torrents to qBittorrent at exit, or control the ones already loaded."""
        if not task.accepted:
            return
        config = self.prepare_config(config)
        if not config['enabled']:
            return
        self.connect(config)
        if config['action'] == 'add':
            self.add_entries(task, config)
        else:
            self.control_entries(task, config)


class FromQBitTorrent:
    schema = {
        'type': 'object',
        'properties': {
            'category': {'type': 'string'},
            'completed': {'type': 'boolean'},
            'username': {'type': 'string'},
            'password': {'type': 'string'},
            'api_key': {'type': 'string'},
            'host': {'type': 'string'},
            'port': {'type': 'integer'},
        },
        'additionalProperties': False,
        'required': ['host', 'port'],
        'anyOf': [{'required': ['api_key']}, {'required': ['username', 'password']}],
    }

    @staticmethod
    def client(
        host: str,
        port: int,
        username: str | None = None,
        password: str | None = None,
        api_key: str | None = None,
    ):
        """Import client or abort task."""
        try:
            import qbittorrentapi
        except ImportError:
            raise plugin.DependencyError(issued_by='from_qbittorrent', missing='qbittorrent-api')

        return qbittorrentapi.Client(
            host=host, port=port, username=username, password=password, api_key=api_key
        )

    def on_task_input(self, task, config):
        client = self.client(
            config['host'],
            int(config['port']),
            config.get('username'),
            config.get('password'),
            config.get('api_key'),
        )

        for torrent in client.torrents_info():
            if 'category' in config:
                logger.debug('filtered `{}` by wrong category', torrent['name'])
                if torrent['category'] != config['category']:
                    continue

            if 'completed' in config and not torrent.state_enum.is_complete:
                logger.debug('filtered `{}` by not completed', torrent['name'])
                continue

            yield Entry(
                title=torrent['name'],
                url=torrent['magnet_uri'],
                content_files=[f['name'] for f in torrent.files],
                content_size=torrent['size'],
                torrent_info_hash=torrent['infohash_v1'],
                torrent_info_hash_v2=torrent['infohash_v2'],
                torrent_seeds=torrent['num_seeds'],
                torrent_peers=torrent['num_leechs'],
                qbittorrent_ratio=torrent['ratio'],
                qbittorrent_category=torrent['category'],
                qbittorrent_tags=torrent['tags'],
                qbittorrent_state=torrent['state'],
                qbittorrent_eta=torrent['eta'],
                qbittorrent_added_on=pendulum.from_timestamp(torrent['added_on']),
                qbittorrent_completion_on=pendulum.from_timestamp(torrent['completion_on']),
                qbittorrent_completed_path=torrent['content_path'],
                qbittorrent_download_path=torrent['download_path'],
                qbittorrent_save_path=torrent['save_path'],
                qbittorrent_size=torrent['size'],
                qbittorrent_dl_speed=torrent['dlspeed'],
                qbittorrent_up_speed=torrent['upspeed'],
                qbittorrent_is_checking=torrent.state_enum.is_checking,
                qbittorrent_is_complete=torrent.state_enum.is_complete,
                qbittorrent_is_downloading=torrent.state_enum.is_downloading,
                qbittorrent_is_errored=torrent.state_enum.is_errored,
                qbittorrent_is_paused=torrent.state_enum.is_paused,
                qbittorrent_is_uploading=torrent.state_enum.is_uploading,
            )


@event('plugin.register')
def register_plugin():
    plugin.register(OutputQBitTorrent, 'qbittorrent', api_ver=2)
    plugin.register(FromQBitTorrent, 'from_qbittorrent', api_ver=2)
