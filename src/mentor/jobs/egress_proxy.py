"""A forward proxy for the headless Chromium that renders a job page (D104, F-05).

The page's JavaScript is someone else's code, and the browser used to resolve every host itself:
`fetch.render` checked a name with one DNS lookup and Chromium then looked it up again to
connect, so an answer that changed in between (DNS rebinding) could take it to our own network.

Now the browser is given this proxy (and told to resolve nothing itself, `fetch.BROWSER_ARGS`).
For each `CONNECT host:443` the proxy resolves the name once, refuses it unless every answer is
public (`fetch.checked_host`) and opens the connection to *that address*, so what was checked is
what is used. The TLS handshake stays between Chromium and the site, with the name, so
certificates are still verified.

Deliberately small. Only HTTPS tunnels to port 443; no plain HTTP (a page served over http is
not rendered: the fallback is the user pasting the text, like any other failure), no other
ports, no other methods. A few limits keep a page from using the worker as a relay: connections
at a time, bytes per tunnel, idle time and header size.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable

from mentor.jobs.errors import NeedsManualError
from mentor.jobs.fetch import Resolver, checked_host, resolve

log = logging.getLogger(__name__)

type Connector = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]

HTTPS_PORT = 443
MAX_HEADER_BYTES = 16 * 1024
MAX_CONNECTIONS = 32
MAX_TUNNEL_BYTES = 25 * 1024 * 1024  # both directions, per tunnel
IDLE_SECONDS = 30.0
CONNECT_SECONDS = 10.0
HOST_CHARS = re.compile(r"[0-9A-Za-z.:-]{1,253}")  # a name or an IP literal, nothing else

REFUSALS = {
    400: "Bad Request",
    403: "Forbidden",
    405: "Method Not Allowed",
    502: "Bad Gateway",
    503: "Service Unavailable",
}


async def _answer(writer: asyncio.StreamWriter, status: int) -> None:
    writer.write(f"HTTP/1.1 {status} {REFUSALS[status]}\r\nConnection: close\r\n\r\n".encode())
    with contextlib.suppress(OSError):
        await writer.drain()


async def _copy(
    source: asyncio.StreamReader, sink: asyncio.StreamWriter, budget: list[int]
) -> None:
    """Bytes one way until either side ends, goes quiet for too long or the budget is spent."""
    try:
        while data := await asyncio.wait_for(source.read(64 * 1024), IDLE_SECONDS):
            budget[0] -= len(data)
            if budget[0] < 0:
                return
            sink.write(data)
            await sink.drain()
    except (OSError, TimeoutError, asyncio.IncompleteReadError):
        return


async def _tunnel(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream_writer: asyncio.StreamWriter,
) -> None:
    budget = [MAX_TUNNEL_BYTES]
    both = [
        asyncio.create_task(_copy(client_reader, upstream_writer, budget)),
        asyncio.create_task(_copy(upstream_reader, client_writer, budget)),
    ]
    try:
        await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in both:
            task.cancel()
        await asyncio.gather(*both, return_exceptions=True)
        upstream_writer.close()


def _parse_connect(head: bytes) -> tuple[str, int] | int:
    """(host, port) of a `CONNECT host:port HTTP/1.x` request line, or the status to refuse with."""
    try:
        line = head.split(b"\r\n", 1)[0].decode("ascii")
    except UnicodeDecodeError:
        return 400
    method, _, rest = line.partition(" ")
    target, _, version = rest.rpartition(" ")
    if not method or not target or not version.startswith("HTTP/1."):
        return 400
    if method != "CONNECT":
        return 405
    host, _, port_text = target.rpartition(":")
    host = host.removeprefix("[").removesuffix("]")  # an IPv6 literal comes bracketed
    if not HOST_CHARS.fullmatch(host) or not port_text.isdigit():
        return 400
    if int(port_text) != HTTPS_PORT:
        return 403
    return host, HTTPS_PORT


@contextlib.asynccontextmanager
async def egress_proxy(
    resolver: Resolver = resolve,
    connector: Connector = asyncio.open_connection,
) -> AsyncIterator[int]:
    """Serve on 127.0.0.1 for the length of the `async with`; yields the port."""
    writers: set[asyncio.StreamWriter] = set()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if len(writers) >= MAX_CONNECTIONS:
                await _answer(writer, 503)
                return
            writers.add(writer)
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), IDLE_SECONDS)
            parsed = _parse_connect(head)
            if isinstance(parsed, int):
                await _answer(writer, parsed)
                return
            host, port = parsed
            try:
                address = await checked_host(host, port, resolver)
            except NeedsManualError:
                log.info("render proxy refused a tunnel: not a public address")
                await _answer(writer, 403)
                return
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    connector(address, port), CONNECT_SECONDS
                )
            except (OSError, TimeoutError):
                await _answer(writer, 502)
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _tunnel(reader, writer, upstream_reader, upstream_writer)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return  # a broken or oversized request: just hang up
        finally:
            writers.discard(writer)
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, limit=MAX_HEADER_BYTES)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        for writer in list(writers):
            writer.close()
        await server.wait_closed()
