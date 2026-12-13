import os
from dataclasses import dataclass

from requests import RequestException, Session
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .errors import BlobDownloadError

# (connect timeout, read timeout) in seconds. A dead CDN must not hang the run forever.
_DEFAULT_TIMEOUT = (10, 60)

_session: Session | None = None
_session_pid: int | None = None


class _TimeoutHTTPAdapter(HTTPAdapter):
    """Applies a default timeout to every request that doesn't set one explicitly."""

    def __init__(self, *args, timeout=None, **kwargs):
        self._timeout = timeout
        super().__init__(*args, **kwargs)

    def send(
        self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None
    ):
        if timeout is None:
            timeout = self._timeout
        return super().send(request, stream, timeout, verify, cert, proxies)


def get_session() -> Session:
    """
    Return a pooled, retrying requests.Session for the current process.

    Connection pooling, retries and a default timeout are configured on the
    adapter, so callers can just use ``get_session().get(url)``.

    The session is cached per-PID: after a fork the child gets a fresh session
    instead of reusing the parent's connection pool (whose open sockets are
    unsafe to share across processes).
    """
    global _session, _session_pid

    pid = os.getpid()
    if _session is not None and _session_pid == pid:
        return _session

    session = Session()
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=(500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
    )
    adapter = _TimeoutHTTPAdapter(
        timeout=_DEFAULT_TIMEOUT,
        pool_connections=32,
        pool_maxsize=32,
        max_retries=retry,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    _session = session
    _session_pid = pid
    return session


def fetch_url(url: str) -> bytes:
    resp = get_session().get(url)
    if resp.status_code != 200:
        raise BlobDownloadError(f"{url}: {resp.status_code}")

    return resp.content


@dataclass
class Mirrors:
    """
    Hosts serving the same paths, tried from the last one that answered
    """

    hosts: tuple[str, ...]
    _start: int = 0

    def get(self, path: str) -> bytes:
        failures = []
        for offset in range(len(self.hosts)):
            index = (self._start + offset) % len(self.hosts)
            url = f"{self.hosts[index]}/{path}"
            try:
                data = fetch_url(url)
            except (BlobDownloadError, RequestException) as error:
                failures.append(str(error))
                continue

            self._start = index
            return data

        raise BlobDownloadError(", ".join(failures))
