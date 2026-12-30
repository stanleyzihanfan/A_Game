"""
Reverse routing from the control plane to game instances.

The control plane is the only port anyone connects to. A request that names an
instance under ``/lane/<token>/...`` is forwarded to that instance's loopback
port and the response streamed back. Everything else is answered by the
control plane's own routes.

Why a hand-written proxy rather than a WSGI one
-----------------------------------------------
The game socket is a **WebSocket upgrade**, which is a connection-level
protocol negotiation. It must be tunnelled byte-for-byte in both directions for
as long as the game is played. No reasonable WSGI middleware does that, and the
plain HTTP requests in the same app are few and small (the page, a handful of
scripts, and JSON), so raw ``socket`` proxying for both cases is both simpler
and more honest: one code path, one place to understand.

The upgrade is detected by sniffing the request headers (they are read in full
before any decision), so the same handler routes both cases. Both directions are
streamed with ``select`` rather than buffered whole, so a long game session does
not accumulate in memory.
"""
import socket, select, time

# -- Limits -------------------------------------------------------------------
# Headers are fully buffered to make the routing decision, so they need a bound:
# a client streaming unbounded header bytes would otherwise grow this process
# without limit. 64 KiB is far beyond any real browser request.
MAX_HEADER_BYTES = 64 * 1024
# Once upgraded, a connection is idle-tunnelled; this only bounds how long a
# single select() blocks so shutdown is responsive.
SELECT_TIMEOUT = 1.0
# Copied in chunks to keep memory flat for the lifetime of a tunnel.
CHUNK = 65536

# Headers the proxy must not forward verbatim in either direction.
#   - Connection is handled explicitly per direction (see rewrite_head): it is
#     hop-by-hop, and its value decides whether this request is an upgrade, so
#     copying the client's value verbatim is exactly what we must do for
#     WebSocket and exactly what we must not do for plain HTTP.
#   - The others are also hop-by-hop: they describe one connection, not the
#     end-to-end exchange.
#   - Accept-Encoding is stripped so the instance never compresses: a compressed
#     body would have to be decoded only to be re-framed, and these responses are
#     tiny.
#
# NOTE: "upgrade" is deliberately NOT in this set. It is the header that makes a
# WebSocket handshake a handshake, and dropping it turns the request into an
# ordinary GET for a path that only exists as a socket route -- the instance
# then answers 404 and the game never connects.
HOP_BY_HOP = {
    "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding",
}


def _canonical_header_name(name):
    """Restore a header name's usual capitalisation.

    Headers are case-insensitive, but they are still read by humans and by the
    occasional picky tool, and lowercasing everything on the way through looks
    like corruption in a packet capture.

    :param name: Header name in any case
    :return: e.g. "Sec-WebSocket-Key"
    """
    return "-".join(part.capitalize() for part in name.split("-"))


def read_request_head(conn):
    """Read the request line and headers from `conn` up to the blank line.

    :param conn: Client socket
    :return: (head bytes, leftover body bytes) or (None, b"") if the peer closed
        before sending a complete head
    :raises ValueError: if the head exceeds MAX_HEADER_BYTES
    """
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(CHUNK)
        if not chunk:
            return None, b""
        buf += chunk
        if len(buf) > MAX_HEADER_BYTES:
            raise ValueError("request headers too large")
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head, rest


def parse_head(head):
    """Split a request head into its request line and header list.

    :param head: Raw head bytes (no trailing blank line)
    :return: (request_line str, list of (lowercased name, value) tuples)
    """
    text = head.decode("iso-8859-1")
    lines = text.split("\r\n")
    request_line = lines[0]
    headers = []
    for line in lines[1:]:
        if not line:
            continue
        name, _, value = line.partition(":")
        headers.append((name.strip().lower(), value.strip()))
    return request_line, headers


def is_websocket_upgrade(headers):
    """Return True if these headers request a WebSocket upgrade."""
    h = dict(headers)
    return h.get("upgrade", "").lower() == "websocket"


def is_base_pathless(environ):
    """Return True if a request has no URL base in front of its path.

    A page's own requests carry the base the page was served under:
    ``ws://host/lane/<token>/server`` and ``/lane/<token>/client/x.js``. A
    request for ``/server`` or ``/client/x.js`` instead came from something
    that dropped that base -- most commonly the client's own root-absolute URLs,
    which are right for the merged single-game server and wrong for a guest
    behind the lobby.

    :param environ: WSGI environment
    :return: True when neither SCRIPT_NAME nor PATH_INFO names a base
    """
    if (environ.get("SCRIPT_NAME") or "").strip("/"):
        return False
    path = environ.get("PATH_INFO") or ""
    return not path.startswith("/lane/")


def rewrite_head(head, new_path, host_port):
    """Rewrite the request-target and Host header for the instance.

    The instance is a separate Flask app whose routes are mounted at the root,
    so ``/lane/<token>/client/x.js`` has to become ``/client/x.js``. The Host
    header is rewritten too, because Flask builds absolute URLs from it and would
    otherwise emit links back to the control plane's root.

    An upgrade request keeps its ``Upgrade`` and ``Connection: Upgrade`` headers
    untouched -- they are what make it a WebSocket handshake rather than a plain
    GET for a path the instance serves only as a socket route. Everything else
    is forwarded with ``Connection: close``, so a response needs no length
    framing.

    :param head: Raw request head bytes
    :param new_path: Request-target to send upstream (path + optional query)
    :param host_port: ``host:port`` the upstream instance listens on
    :return: Rewritten head bytes, including the terminating blank line
    """
    request_line, headers = parse_head(head)
    method = request_line.split(" ", 1)[0]
    upgrading = is_websocket_upgrade(headers)
    out = [f"{method} {new_path} HTTP/1.1"]
    saw_host = False
    saw_connection = False
    for name, value in headers:
        if name in HOP_BY_HOP:
            continue
        if name == "connection":
            # Replacing this changes whether the request is an upgrade.
            saw_connection = True
            if upgrading:
                out.append("Connection: Upgrade")
            continue
        if name == "host":
            out.append(f"Host: {host_port}")
            saw_host = True
            continue
        out.append(f"{_canonical_header_name(name)}: {value}")
    if not saw_host:
        out.append(f"Host: {host_port}")
    if not saw_connection:
        out.append("Connection: Upgrade" if upgrading else "Connection: close")
    return ("\r\n".join(out) + "\r\n\r\n").encode("iso-8859-1")


def read_full_response(upstream):
    """Read one complete HTTP response from `upstream`.

    The request is sent with ``Connection: close``, so the response is simply
    everything until EOF — no chunked or Content-Length parsing needed. These
    responses are small (a page, a script, a JSON blob), so buffering them is
    the simplest correct thing; the game socket, which is long-lived, takes the
    tunnel path instead.

    :param upstream: Upstream socket
    :return: (status_line str, list of (name, value) headers, body bytes)
    :raises OSError: if the upstream connection fails mid-response
    """
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = upstream.recv(CHUNK)
        if not chunk:
            raise OSError("upstream closed before sending response headers")
        buf += chunk
    head, _, body = buf.partition(b"\r\n\r\n")
    while True:
        chunk = upstream.recv(CHUNK)
        if not chunk:
            break
        body += chunk

    lines = head.decode("iso-8859-1").split("\r\n")
    # WSGI's start_response wants "200 OK", not the wire form
    # "HTTP/1.1 200 OK", so drop the version token.
    status = lines[0].split(" ", 1)[1] if " " in lines[0] else lines[0]
    headers = []
    for line in lines[1:]:
        if not line:
            continue
        name, _, value = line.partition(":")
        lname = name.strip().lower()
        # Connection is dropped here because these are complete, framed
        # responses whose body ends at EOF; forwarding the upstream's
        # "Connection: close" adds nothing and WSGI would set its own.
        if lname in HOP_BY_HOP or lname == "connection":
            continue
        headers.append((name.strip(), value.strip()))
    return status, headers, body


def pump(client, upstream, client_leftover=b"", on_bytes=None):
    """Stream bytes between client and upstream until either side closes.

    Used for WebSocket tunnels, where both directions stay open for the whole
    game session. Returns when either peer closes or the connection breaks.

    :param client: Client socket
    :param upstream: Upstream socket
    :param client_leftover: Bytes already read from the client (the request body
        that arrived with the headers) to forward before streaming
    :param on_bytes: Optional callback invoked with each chunk moved
    """
    if client_leftover:
        upstream.sendall(client_leftover)
        if on_bytes:
            on_bytes(len(client_leftover))
    sockets = [client, upstream]
    while True:
        try:
            readable, _, errored = select.select(sockets, [], sockets, SELECT_TIMEOUT)
        except OSError:
            return
        if errored:
            return
        if not readable:
            continue
        for src in readable:
            dst = upstream if src is client else client
            try:
                data = src.recv(CHUNK)
            except OSError:
                return
            if not data:
                return
            try:
                dst.sendall(data)
            except OSError:
                return
            if on_bytes:
                on_bytes(len(data))


def pipe_response(upstream, client, on_bytes=None):
    """Copy an upstream HTTP response (headers + body) to the client to EOF.

    The instance is asked for ``Connection: close``, so the response ends with
    the socket rather than needing chunked/length parsing here.

    :param upstream: Upstream socket
    :param client: Client socket
    """
    while True:
        try:
            data = upstream.recv(CHUNK)
        except OSError:
            return
        if not data:
            return
        try:
            client.sendall(data)
        except OSError:
            return
        if on_bytes:
            on_bytes(len(data))
