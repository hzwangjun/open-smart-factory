"""Bounded JSON HTTP transport shared by adapters. No SDK or background service."""
import ipaddress
import json
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler


class IntegrationError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_url(url):
    try:
        p = urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.fragment:
            raise ValueError()
        addresses = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == 'https' else 80))
        for row in addresses:
            ip = ipaddress.ip_address(row[4][0])
            if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                raise ValueError()
    except (ValueError, OSError):
        raise IntegrationError('接口地址无效、无法解析或指向禁止访问的地址') from None
    return url


def request_json(url, *, method='POST', payload=None, headers=None, timeout=10):
    validate_url(url)
    raw = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if raw and len(raw) > 1024 * 1024:
        raise IntegrationError('请求内容超过 1MB')
    request = Request(url, data=raw, method=method, headers={
        'Content-Type': 'application/json', 'Accept': 'application/json', **(headers or {})})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=min(max(timeout, 1), 30)) as response:
            body = response.read(2 * 1024 * 1024 + 1)
            if len(body) > 2 * 1024 * 1024:
                raise IntegrationError('响应超过 2MB')
            return response.status, json.loads(body.decode('utf-8')) if body else {}
    except HTTPError as error:
        # Remote bodies can echo credentials. Never expose them in errors/logs.
        raise IntegrationError(f'远端返回 HTTP {error.code}，请检查鉴权、接口路径及远端日志') from None
    except (URLError, OSError, TimeoutError):
        raise IntegrationError('连接失败或超时，请检查地址与网络') from None
    except (UnicodeError, json.JSONDecodeError):
        raise IntegrationError('远端未返回有效 JSON') from None
