"""Small anonymous availability check for software ZIPs on either host."""
import requests

from modules.app_update_services.sources import release_response
from modules.http_socks_bridge import ProxyBridgePool
from modules.network_policy import NetworkChannel, configured_proxy_channels


def _check_response(response, size):
    headers = response.headers
    if response.status_code == 206:
        if headers.get('Content-Range') != f'bytes 0-3/{size}' or headers.get('Content-Length', '4') != '4':
            raise ValueError('Public ZIP range or size mismatch')
    elif response.status_code == 200:
        if headers.get('Content-Length') != str(size):
            raise ValueError('Public ZIP size mismatch')
    else:
        raise ValueError(f'Public ZIP unavailable (HTTP {response.status_code})')
    if headers.get('Content-Encoding', 'identity').lower() != 'identity':
        raise ValueError('Unexpected public ZIP encoding')
    if next(response.iter_content(chunk_size=4), b'') != b'PK\x03\x04':
        raise ValueError('Invalid public ZIP header')


def probe_archive(url, size):
    routes = configured_proxy_channels() + [NetworkChannel('direct', 'direct')]
    headers = {'Range': 'bytes=0-3', 'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'}
    with requests.Session() as session, ProxyBridgePool() as bridges:
        session.trust_env = False
        for route in routes:
            for _ in range(2):
                try:
                    proxy = bridges.http_proxy(route.proxy_url)
                    proxies = {'http': proxy, 'https': proxy} if proxy else {}
                    with release_response(session, url, proxies=proxies, timeout=(8, 12),
                                          headers=headers, stream=True) as response:
                        return _check_response(response, size)
                except requests.exceptions.SSLError:
                    raise
                except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as exc:
                    last = exc
    raise RuntimeError('Public ZIP probe failed on all routes') from last
