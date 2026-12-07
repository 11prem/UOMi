"""Keep the server from being aimed at internal addresses (SSRF) through a UnifiedPush endpoint.

A UnifiedPush endpoint is a URL the server itself calls. Without a check, a signed-in person could register
`https://localhost/...` or a cloud metadata address and have the server call it. Only public https addresses pass, unless
PUSH_ALLOW_PRIVATE_ENDPOINTS is on (a self-hosted ntfy on your own network; production refuses that setting).

The check runs when the phone registers and again just before each send. A host's address can change between the two (DNS
rebinding), so the sender also refuses redirects; together they close the usual routes, not every possible one.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

from app.config import settings


class EndpointRefused(ValueError):
    """The endpoint is not an address the server may call. The message is safe to show to the app."""


class EndpointUnreachable(ValueError):
    """The host's name could not be looked up right now. A temporary problem: try again later."""


def assert_endpoint_allowed(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise EndpointRefused("The endpoint must be an https:// address.")
    if settings.PUSH_ALLOW_PRIVATE_ENDPOINTS:
        return
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise EndpointUnreachable("The endpoint's host could not be found.") from None
    for *_, sockaddr in found:
        address = ipaddress.ip_address(sockaddr[0].split("%")[0])
        if not address.is_global:
            raise EndpointRefused("The endpoint must be a public address.")
