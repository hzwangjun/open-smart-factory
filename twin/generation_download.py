"""Download untrusted model URLs without credentials, redirects outside the allowlist or DNS rebinding."""
import http.client
import ipaddress
import socket
import time
from urllib.parse import urlsplit, urljoin
from openplatform.http_client import IntegrationError


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, address):
        super().__init__(host, port, timeout=15)
        self.address = address

    def connect(self):
        stream = socket.create_connection((self.address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(stream, server_hostname=self.host)


def download_model(url, hosts, path, max_bytes):
    started = time.monotonic()
    for _ in range(4):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password or parsed.fragment or parsed.port not in (None, 443):
            raise IntegrationError('模型下载地址不在已配置的 HTTPS 域名范围内')
        try:
            addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
                raise IntegrationError('模型下载地址必须指向公共网络，不能访问内网或本机')
            with PinnedHTTPS(parsed.hostname, 443, addresses[0][4][0]) as connection:
                connection.request('GET', parsed.path + ('?' + parsed.query if parsed.query else ''), headers={'Accept':'model/gltf-binary,application/octet-stream'})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.getheader('Location', ''))
                    continue
                if response.status != 200:
                    raise IntegrationError(f'模型下载失败（HTTP {response.status}）')
                length = response.getheader('Content-Length')
                if length and (not length.isdigit() or int(length) > max_bytes):
                    raise IntegrationError('生成结果超过当前源文件大小上限')
                size = 0
                with path.open('wb') as stream:
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        if not size and chunk[:4] != b'glTF':
                            raise IntegrationError('生成服务返回的文件不是 GLB，请选择 GLB 输出')
                        size += len(chunk)
                        if size > max_bytes or time.monotonic() - started > 120:
                            raise IntegrationError('生成结果过大或下载超时')
                        stream.write(chunk)
                if size < 20:
                    raise IntegrationError('生成模型文件为空或不完整')
                return
        except IntegrationError:
            raise
        except (OSError, ValueError, http.client.HTTPException):
            raise IntegrationError('模型下载连接失败或响应无效，请核对服务端任务') from None
    raise IntegrationError('模型下载重定向次数过多')
