import urllib.parse
import urllib.request


def opener_for(url: str):
    """本机地址绕过代理，外部地址沿用系统代理设置。"""
    host = urllib.parse.urlparse(url).hostname
    if host in ("127.0.0.1", "localhost", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener()
