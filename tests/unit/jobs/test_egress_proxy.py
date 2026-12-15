"""The render proxy (D104, F-05): a tunnel goes to the address that was checked, never to a name
the browser looked up itself. A fake resolver and a fake connector, an echo server for the far
end: no network."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from mentor.jobs import egress_proxy

PUBLIC = "93.184.216.34"


class Network:
    """A resolver and a connector that record what the proxy asked for. `answers` are handed out
    one per lookup, so a second lookup of the same name can return something else (rebinding)."""

    def __init__(self, *answers: list[str], echo_port: int) -> None:
        self.answers = list(answers)
        self.lookups: list[tuple[str, int]] = []
        self.connections: list[tuple[str, int]] = []
        self.echo_port = echo_port

    async def resolve(self, host: str, port: int) -> list[str]:
        self.lookups.append((host, port))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    async def connect(
        self, address: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        self.connections.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.echo_port)


@pytest.fixture
async def echo_port() -> AsyncIterator[int]:
    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while data := await reader.read(1024):
            writer.write(data)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()


async def ask(
    port: int, request: bytes
) -> tuple[bytes, asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    return head, reader, writer


def connect(target: str) -> bytes:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()


async def test_a_tunnel_goes_to_the_checked_address_and_the_name_is_looked_up_once(
    echo_port: int,
) -> None:
    # The second answer would be the private address a rebinding server hands out after the check.
    net = Network([PUBLIC], ["10.0.0.5"], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        head, reader, writer = await ask(port, connect("jobs.example.com:443"))
        writer.write(b"hello")
        await writer.drain()
        echoed = await asyncio.wait_for(reader.readexactly(5), 5)
        writer.close()

    assert head.startswith(b"HTTP/1.1 200")
    assert echoed == b"hello"
    assert net.lookups == [
        ("jobs.example.com", 443)
    ]  # once: nothing to change between check and use
    assert net.connections == [(PUBLIC, 443)]  # the address, not the name


@pytest.mark.parametrize(
    "address", ["10.0.0.5", "192.168.1.9", "172.16.0.1", "127.0.0.1", "169.254.169.254", "::1"]
)
async def test_a_name_that_resolves_to_a_private_address_is_refused(
    address: str, echo_port: int
) -> None:
    net = Network([address], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        head, _, writer = await ask(port, connect("evil.example.com:443"))
        writer.close()

    assert head.startswith(b"HTTP/1.1 403")
    assert net.connections == []


async def test_one_private_answer_among_public_ones_refuses_the_name(echo_port: int) -> None:
    net = Network([PUBLIC, "10.0.0.5"], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        head, _, writer = await ask(port, connect("mixed.example.com:443"))
        writer.close()

    assert head.startswith(b"HTTP/1.1 403") and net.connections == []


async def test_an_ip_literal_in_the_request_is_checked_like_a_name(echo_port: int) -> None:
    async def literal(host: str, port: int) -> list[str]:
        return [host]  # what getaddrinfo does for an address

    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(literal, net.connect) as port:
        private, _, w1 = await ask(port, connect("10.0.0.5:443"))
        bracketed, _, w2 = await ask(port, connect("[::1]:443"))
        w1.close()
        w2.close()

    assert private.startswith(b"HTTP/1.1 403") and bracketed.startswith(b"HTTP/1.1 403")
    assert net.connections == []


@pytest.mark.parametrize(
    ("request_bytes", "status"),
    [
        (connect("jobs.example.com:8080"), b"403"),  # only the default HTTPS port
        (connect("jobs.example.com:80"), b"403"),
        (b"GET http://jobs.example.com/vaga HTTP/1.1\r\nHost: jobs.example.com\r\n\r\n", b"405"),
        (b"POST / HTTP/1.1\r\n\r\n", b"405"),
        (connect("jobs.example.com"), b"400"),  # no port
        (connect("jobs example.com:443"), b"400"),  # not a host name
        (connect("a.example.com@10.0.0.5:443"), b"400"),  # user-info tricks
        (b"NOT AN HTTP REQUEST\r\n\r\n", b"400"),
    ],
)
async def test_anything_but_an_https_tunnel_is_refused(
    request_bytes: bytes, status: bytes, echo_port: int
) -> None:
    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        head, _, writer = await ask(port, request_bytes)
        writer.close()

    assert head.startswith(b"HTTP/1.1 " + status)
    assert net.connections == []


async def test_an_oversized_request_is_hung_up_on(echo_port: int) -> None:
    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"CONNECT " + b"a" * (egress_proxy.MAX_HEADER_BYTES * 2))
        await writer.drain()
        rest = await asyncio.wait_for(reader.read(), 5)  # ends: the proxy closed the connection
        writer.close()

    assert rest == b"" and net.connections == []


async def test_a_failed_connection_is_a_bad_gateway() -> None:
    async def refuse(address: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        raise ConnectionRefusedError

    async def public(host: str, port: int) -> list[str]:
        return [PUBLIC]

    async with egress_proxy.egress_proxy(public, refuse) as port:
        head, _, writer = await ask(port, connect("down.example.com:443"))
        writer.close()

    assert head.startswith(b"HTTP/1.1 502")


async def test_connections_are_limited(monkeypatch: pytest.MonkeyPatch, echo_port: int) -> None:
    monkeypatch.setattr(egress_proxy, "MAX_CONNECTIONS", 1)
    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        first, _, w1 = await ask(port, connect("one.example.com:443"))  # holds the only slot
        second, _, w2 = await ask(port, connect("two.example.com:443"))
        w1.close()
        w2.close()

    assert first.startswith(b"HTTP/1.1 200") and second.startswith(b"HTTP/1.1 503")


async def test_a_tunnel_stops_after_its_byte_budget(
    monkeypatch: pytest.MonkeyPatch, echo_port: int
) -> None:
    monkeypatch.setattr(egress_proxy, "MAX_TUNNEL_BYTES", 10)
    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        _, reader, writer = await ask(port, connect("big.example.com:443"))
        writer.write(b"x" * 64)
        await writer.drain()
        rest = await asyncio.wait_for(reader.read(), 5)  # the proxy closes instead of relaying
        writer.close()

    assert len(rest) < 64


async def test_the_proxy_is_gone_when_the_block_ends(echo_port: int) -> None:
    net = Network([PUBLIC], echo_port=echo_port)

    async with egress_proxy.egress_proxy(net.resolve, net.connect) as port:
        _, _, writer = await ask(port, connect("open.example.com:443"))  # a tunnel still open

    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)
    writer.close()
