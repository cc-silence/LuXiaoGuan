"""Authenticated R2 inventory using only the project's isolated publisher identity."""
import json
import os
import re
import subprocess
import time
from urllib.parse import quote
import requests
from . import cloudflare


class StorageTransportError(ValueError):
    """A network failure, distinct from an authoritative HTTP rejection."""


class UploadStream:
    """Keep transfer memory bounded and enforce one overall upload deadline."""
    def __init__(self,source,deadline):self.source,self.deadline=source,deadline
    def read(self,size=-1):
        if time.monotonic()>=self.deadline:raise requests.Timeout("Upload deadline exceeded")
        return self.source.read(min(size if size>=0 else 65536,65536))
    def __getattr__(self,name):return getattr(self.source,name)


class StorageAPI:
    def __init__(self):
        config = json.loads((cloudflare.INFRA / "wrangler.json").read_text(encoding="utf-8"))
        identity = cloudflare.account()
        account = identity.get("id", "")
        bindings = config.get("r2_buckets", [])
        if (not re.fullmatch(r"[a-f0-9]{32}", account) or config.get("account_id") != account
                or not any(row.get("bucket_name") == cloudflare.BUCKET for row in bindings)):
            raise ValueError("Publisher account/bucket identity differs from project configuration")
        env = cloudflare.environment()
        process = subprocess.run(cloudflare.command("auth", "token", "--json"), cwd=cloudflare.INFRA,
            env=env, capture_output=True, timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if process.returncode:
            raise ValueError("Isolated publisher authentication is unavailable; upload stopped")
        try:
            credentials = json.loads(process.stdout)
            token = credentials.get("token")
        except (ValueError, TypeError):
            raise ValueError("Invalid isolated publisher authentication response") from None
        if credentials.get("type") not in ("oauth", "api_token") or not isinstance(token, str) or not token:
            raise ValueError("Only the isolated publisher's token authentication is accepted")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["Authorization"] = "Bearer " + token
        self.session.proxies = {key: env[name] for key, name in (("https", "HTTPS_PROXY"), ("http", "HTTP_PROXY")) if env.get(name)}
        self.base = "https://api.cloudflare.com/client/v4/accounts/" + account + "/r2/buckets/" + cloudflare.BUCKET + "/objects"

    def _request(self, method, suffix="", *, limit=2*1024*1024, **kwargs):
        attempts = 3 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                with self.session.request(method, self.base + suffix, timeout=(15, 45),
                                          allow_redirects=False, stream=True, **kwargs) as response:
                    if response.status_code != 200 and not (method == "DELETE" and response.status_code == 204):
                        raise ValueError("Cloudflare storage API returned HTTP " + str(response.status_code))
                    chunks, size = [], 0
                    for data in response.iter_content(65536):
                        size += len(data)
                        if size > limit: raise ValueError("Cloudflare storage response exceeds metadata limit")
                        chunks.append(data)
                    return b"".join(chunks)
            except requests.RequestException as exc:
                if attempt + 1 == attempts:
                    raise StorageTransportError("Cloudflare storage API unavailable ("+type(exc).__name__+"); publication stopped") from None
                time.sleep(2)

    @staticmethod
    def _key(key):
        if not isinstance(key, str) or not key or key.startswith("/") or ".." in key.split("/"):
            raise ValueError("Invalid owned release object key")
        return "/" + quote(key, safe="/")

    def inventory(self):
        rows, seen, cursor = {}, set(), ""
        for _ in range(100):
            params = {"limit": 1000}
            if cursor: params["cursor"] = cursor
            data = json.loads(self._request("GET", params=params))
            if data.get("success") is not True: raise ValueError("Cloudflare rejected storage inventory")
            result = data.get("result")
            page = result.get("objects") if isinstance(result, dict) else result
            if not isinstance(page, list): raise ValueError("Invalid Cloudflare object inventory")
            for row in page:
                if not isinstance(row, dict): raise ValueError("Invalid Cloudflare object metadata")
                key, size = row.get("key"), row.get("size")
                if not isinstance(key, str) or key in rows or type(size) is not int or not 0 <= size <= 10**15:
                    raise ValueError("Invalid Cloudflare object metadata")
                rows[key] = row
            cursor = (result.get("cursor", "") if isinstance(result, dict) else "") or data.get("result_info", {}).get("cursor", "")
            truncated = (result.get("truncated") if isinstance(result, dict) else False) or data.get("result_info", {}).get("truncated", False)
            if truncated and not cursor: raise ValueError("Truncated Cloudflare inventory has no continuation cursor")
            if not cursor: return rows
            if not isinstance(cursor, str) or cursor in seen: raise ValueError("Invalid Cloudflare pagination cursor")
            seen.add(cursor)
        raise ValueError("Cloudflare storage inventory exceeds bounded page limit")

    def read(self, key):
        return self._request("GET", self._key(key), limit=65536)

    def delete(self, row):
        key = row["key"]
        from .storage import archive_version
        if key.startswith('offline/'):
            raise ValueError('Cloudflare offline resources are preserved by owner policy')
        if archive_version(key) is None:
            raise ValueError("Only verified old application archives may be removed")
        etag = row.get("etag")
        if not isinstance(etag, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', etag.strip('"')):
            raise ValueError("Old release has no usable immutable ETag; cleanup stopped")
        headers = {"If-Match": '"' + etag.strip('"') + '"'}
        self._request("DELETE", self._key(key), headers=headers)

    def put(self, path, key, content_type):
        """Stream files with project auth and the configured HTTP/SOCKS routes.

        R2's REST object PUT is atomic; an interrupted request leaves no partial
        object, so immutable keys may resend the identical bytes on the same route.
        """
        from pathlib import Path
        from modules.network_policy import configured_proxy_channels
        path=Path(path).resolve()
        if not path.is_file(): raise ValueError("Publication input is missing")
        routes=configured_proxy_channels()
        if not routes:raise ValueError("Configure a publisher proxy before uploading")
        from modules.http_socks_bridge import ProxyBridgePool
        original=dict(self.session.proxies)
        deadline=time.monotonic()+3600
        last=None
        try:
            with ProxyBridgePool() as bridges:
                for index, route in enumerate(routes):
                    proxy = bridges.http_proxy(route.proxy_url)
                    self.session.proxies = {"http": proxy, "https": proxy} if proxy else {}
                    attempts = 1 if key.startswith("channel/") else 3
                    for attempt in range(attempts):
                        try:
                            with path.open("rb") as source:
                                return self._request("PUT", self._key(key), data=UploadStream(source,deadline), headers={
                                    "Content-Type":content_type,"Content-Length":str(path.stat().st_size),
                                    "cf-r2-data-catalog-check":"true"})
                        except (StorageTransportError, OSError) as exc:
                            # Immutable retries resend identical bytes; mutable channels never retry blindly.
                            last=exc
                            if attempt+1==attempts: break
                            print("Upload connection dropped; retrying the same route",flush=True)
                            if time.monotonic()>=deadline: raise
                    if index+1<len(routes):
                        print("Upload route unavailable; trying next configured proxy",flush=True)
                if last is not None: raise last
        finally:
            self.session.proxies=original

    def clone(self):
        """Reuse verified identity with a separate session for bounded workers."""
        clone=type(self).__new__(type(self))
        clone.base=self.base
        clone.session=requests.Session();clone.session.trust_env=False
        clone.session.headers.update(self.session.headers)
        clone.session.proxies=dict(self.session.proxies)
        return clone

    def delete_retired_update_object(self,row):
        key=row['key']
        if not re.fullmatch(r'(?:blobs/[a-f0-9]{64}\.z|catalog/[a-f0-9]{64}\.json)',key):
            raise ValueError('Only retired incremental objects may use this deletion interface')
        etag=row.get('etag')
        if not isinstance(etag,str) or not re.fullmatch(r'[A-Za-z0-9._-]+',etag.strip('"')):
            raise ValueError('Retired object lacks a usable immutable ETag')
        self._request('DELETE',self._key(key),headers={'If-Match':'"'+etag.strip('"')+'"'})

    def close(self):
        self.session.close()
