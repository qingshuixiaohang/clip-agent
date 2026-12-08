import urllib.parse
import urllib.request
from urllib.error import HTTPError, URLError


TEMPORARY_HTTP_STATUSES = frozenset({408, 502, 503, 504})


def temporary_service_failure(error: OSError) -> bool:
    # Deliberately exclude auth, quota, malformed responses, and arbitrary I/O errors.
    if isinstance(error, HTTPError):
        return error.code in TEMPORARY_HTTP_STATUSES
    if isinstance(error, URLError):
        error = error.reason
    return isinstance(error, TimeoutError)


def opener_for(url: str):
    """本机地址绕过代理，外部地址沿用系统代理设置。"""
    host = urllib.parse.urlparse(url).hostname
    if host in ("127.0.0.1", "localhost", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()
