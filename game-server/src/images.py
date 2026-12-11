#!/usr/bin/env python3
"""Fetch one reward icon, so the backend can keep its own copy.

Why a copy at all
-----------------
A reward's icon is a URL on someone else's site - usually PZwiki. Linking it
from players' browsers ties every crate and shop page to that site staying up
and staying reachable: when PZwiki put its pages behind a Cloudflare challenge,
every icon linked through `Special:FilePath` broke at once. So the backend keeps
the bytes on the reward's own row and serves them itself; this module is how it
gets them, because the backend has no egress (see :mod:`items`).

What it will fetch
------------------
This is an outbound request to an admin-authored URL from the one container that
can reach both the internet and the internal network, so it is narrow on
purpose:

* ``https`` only. Nothing on the compose network speaks TLS, so this alone keeps
  it from being pointed at the database, Redis or the backend.
* Every address the host resolves to must be public - not loopback, private,
  link-local or reserved - checked again on every redirect.
* At most :data:`MAX_BYTES`, and the body must *be* an image by its first bytes
  (PNG, JPEG, GIF or WebP). The declared content type is not trusted, and SVG is
  refused outright: it is a document that can carry script, and it would be
  served from our own origin.

Only the bytes and their sniffed type go back. A failure says why in a sentence,
and never includes the body.

Uses `urllib` like :mod:`workshop` - the image pins a small dependency set.
"""
import base64
import datetime
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request

import config


def _log(message):
    ts = datetime.datetime.now().isoformat()
    print(f"[{ts}][Images] {message}")


MAX_BYTES = config.REWARD_ICON_MAX_BYTES
TIMEOUT = config.REWARD_ICON_TIMEOUT
MAX_REDIRECTS = 3

# (leading bytes, content type). WebP is RIFF....WEBP, checked separately.
_SIGNATURES = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'),
)


def sniff(data):
    """The image type of ``data`` by its first bytes, or None if it is not one we serve."""
    if not data:
        return None
    for magic, content_type in _SIGNATURES:
        if data.startswith(magic):
            return content_type
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _public(address):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url, resolve=socket.getaddrinfo):
    """None if ``url`` may be fetched, else why not.

    ``resolve`` is injectable so the rule can be tested without DNS.
    """
    try:
        parts = urllib.parse.urlsplit(url or '')
    except ValueError:
        return 'Not a valid URL'
    if parts.scheme != 'https':
        return 'Only https icon URLs can be copied'
    host = parts.hostname
    if not host:
        return 'The URL has no host'
    if parts.username or parts.password:
        return 'The URL may not carry credentials'
    try:
        port = parts.port or 443
    except ValueError:
        return 'The URL has an invalid port'
    try:
        answers = resolve(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return f'Could not resolve {host}'
    addresses = {a[4][0] for a in answers}
    if not addresses:
        return f'Could not resolve {host}'
    if not all(_public(a) for a in addresses):
        return f'{host} is not a public address'
    return None


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to a URL that passes :func:`check_url` too."""
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        reason = check_url(newurl)
        if reason:
            raise urllib.error.URLError(f'redirected somewhere refused: {reason}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_CheckedRedirects)


def fetch(url):
    """Download one icon. Returns ``(result, error)``.

    ``result`` is ``{'content_type', 'data'}`` with ``data`` base64-encoded for
    the JSON reply.
    """
    reason = check_url(url)
    if reason:
        return None, reason

    request = urllib.request.Request(url, method='GET', headers={
        'User-Agent': ('Project-Safezone/1.0 (self-hosted Project Zomboid server '
                       'manager; reward icon; '
                       'https://github.com/gramthanos/Project-Safezone)'),
        'Accept': 'image/png,image/webp,image/jpeg,image/gif;q=0.9,*/*;q=0.1',
    })
    try:
        with _opener.open(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        return None, f'The site returned HTTP {e.code}'
    except urllib.error.URLError as e:
        return None, f'Could not fetch the icon: {e.reason}'
    except (TimeoutError, OSError, ValueError) as e:
        return None, f'Could not fetch the icon: {e}'

    if len(data) > MAX_BYTES:
        return None, f'The icon is larger than {MAX_BYTES // 1024} KB'
    content_type = sniff(data)
    if not content_type:
        return None, 'That URL is not a PNG, JPEG, GIF or WebP image'
    return {'content_type': content_type,
            'data': base64.b64encode(data).decode('ascii')}, None
