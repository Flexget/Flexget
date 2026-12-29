"""Small client for the official MyEpisodes REST API (https://api.myepisodes.com/docs)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from loguru import logger
from requests.auth import AuthBase

from flexget.utils import requests
from flexget.utils.requests import RequestException, TimedLimiter

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logger.bind(name='api_myepisodes')

API_DOMAIN = 'api.myepisodes.com'
API_URL = f'https://{API_DOMAIN}/v1'
SITE_URL = 'https://www.myepisodes.com'
API_KEYS_URL = f'{SITE_URL}/api-keys/'

# The API allows writes at 2 requests per second per address
REQUEST_INTERVAL = '0.5 seconds'
# Max page size of the /me/* list endpoints
MY_SHOWS_PAGE_SIZE = 200
# Never wait longer than this when the API asks us to slow down
MAX_RETRY_AFTER = 30

# Task option that makes the plugins raise unexpected errors instead of logging them and
# carrying on. Meant for tests and debugging; it is not the `--test` option.
RAISE_ERRORS_OPTION = 'myepisodes_raise_errors'

API_KEY_MESSAGE = (
    f'MyEpisodes now uses API keys instead of username and password. '
    f'Create a key at {API_KEYS_URL} and set it as `api_key`.'
)


def build_schema(**extra_properties: dict) -> dict:
    """Build the config schema of a MyEpisodes plugin.

    Every plugin needs ``api_key``. The old ``username`` and ``password`` options are refused
    with a message explaining how to get an API key.

    :param extra_properties: Plugin specific options.
    :return: The JSON schema.
    """
    return {
        'type': 'object',
        'properties': {
            'api_key': {'type': 'string', 'minLength': 1},
            **extra_properties,
        },
        'required': ['api_key'],
        'additionalProperties': False,
        'error_required': API_KEY_MESSAGE,
        'error_additionalProperties': (
            '{% if instance.username is defined or instance.password is defined %}'
            + API_KEY_MESSAGE
            + '{% else %}{{ message }}{% endif %}'
        ),
    }


def raise_unexpected_errors(task) -> bool:
    """Tell whether unexpected errors should be raised rather than logged.

    They are raised only when the task option named by :data:`RAISE_ERRORS_OPTION` is set,
    e.g. ``execute_task(name, options={'myepisodes_raise_errors': True})`` in a test.

    :param task: The running task.
    :return: True if the error should be raised.
    """
    return bool(getattr(task.options, RAISE_ERRORS_OPTION, False))


class MyEpisodesError(Exception):
    """An error returned by, or while talking to, the MyEpisodes API."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        self.status = status
        self.code = code
        super().__init__(message)

    @property
    def is_auth_error(self) -> bool:
        """True if the API key is missing, invalid, revoked, or lacks the needed scope."""
        return self.status in (401, 403)


class BearerAuth(AuthBase):
    """Add the API key to a request as a Bearer token.

    FlexGet's request logging prints the keyword arguments of every request at debug level.
    Passing the key this way, rather than in ``headers``, keeps it out of debug logs, and
    unlike session headers it is only sent with this client's requests.
    """

    def __init__(self, api_key: str):
        self._api_key = api_key

    def __call__(self, request):
        request.headers['Authorization'] = f'Bearer {self._api_key}'
        return request

    def __repr__(self) -> str:
        return '<BearerAuth: api key hidden>'


class MyEpisodesApi:
    """Thin wrapper around the MyEpisodes v1 API.

    :param api_key: A MyEpisodes API key
    :param session: A :class:`flexget.utils.requests.Session`, normally ``task.requests``.
    """

    def __init__(self, api_key: str, session: requests.Session | None = None):
        self._auth = BearerAuth(api_key)
        self._session = session or requests.Session()
        self._session.add_domain_limiter(TimedLimiter(API_DOMAIN, REQUEST_INTERVAL), replace=False)

    def _send(self, method: str, url: str, **kwargs) -> Any:
        """Send one HTTP request. Kept separate so tests can replace the transport."""
        return self._session.request(method, url, raise_status=False, **kwargs)

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json: dict | None = None,
        retry: bool = True,
    ) -> dict:
        """Call the API and return the decoded JSON body.

        :raises MyEpisodesError: On a network failure or an error status.
        """
        headers = {'Accept': 'application/json'}
        url = f'{API_URL}{path}'
        try:
            response = self._send(
                method, url, params=params, json=json, headers=headers, auth=self._auth
            )
        except RequestException as e:
            raise MyEpisodesError(f'Error communicating with MyEpisodes: {e}') from e

        if response.status_code == 429 and retry:
            wait = _retry_after(response)
            logger.verbose('MyEpisodes rate limit reached, waiting {} seconds', wait)
            time.sleep(wait)
            return self._request(method, path, params=params, json=json, retry=False)

        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {}

        if response.status_code >= 400:
            error = body.get('error') if isinstance(body, dict) else None
            error = error if isinstance(error, dict) else {}
            code = error.get('code')
            message = error.get('message') or f'HTTP {response.status_code}'
            if response.status_code in (401, 403):
                message = (
                    f'MyEpisodes refused the API key ({message}). Check that the key is valid '
                    f'and has the needed scope ("write" is needed to mark episodes): {API_KEYS_URL}'
                )
            else:
                message = f'MyEpisodes API error: {message}'
            raise MyEpisodesError(message, status=response.status_code, code=code)

        return body if isinstance(body, dict) else {'data': body}

    def iter_my_shows(self, ignored: str = '0') -> Iterator[dict]:
        """Yield the shows on the account.

        :param ignored: ``'0'`` for followed shows, ``'1'`` for dismissed shows, ``'all'`` for both.
        """
        offset = 0
        while True:
            body = self._request(
                'GET',
                '/me/shows',
                params={'ignored': ignored, 'limit': MY_SHOWS_PAGE_SIZE, 'offset': offset},
            )
            shows = [s for s in body.get('data') or [] if isinstance(s, dict)]
            yield from shows
            if not shows or not (body.get('meta') or {}).get('has_more'):
                return
            offset += len(shows)

    def search_shows(self, name: str) -> list[dict]:
        """Search the MyEpisodes catalogue for shows whose name contains ``name``."""
        body = self._request('GET', '/shows', params={'search': name})
        return [s for s in body.get('data') or [] if isinstance(s, dict)]

    def mark_acquired(self, showid: int, season: int, episode: int) -> dict:
        """Mark one episode as acquired. Needs an API key with the ``write`` scope."""
        return self._request(
            'PUT',
            f'/me/episodes/{int(showid)}/{int(season)}/{int(episode)}',
            json={'acquired': True},
        )


def _retry_after(response) -> float:
    try:
        wait = float(response.headers.get('Retry-After', 1))
    except (TypeError, ValueError):
        wait = 1.0
    return min(max(wait, 0.0), MAX_RETRY_AFTER)
