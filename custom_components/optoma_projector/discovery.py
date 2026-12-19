"""Find Optoma projectors: AMX beacons first, then a telnet port scan.

AMX Device Discovery: devices multicast to 239.255.250.250:9131 a beacon like
    AMXB<-SDKClass=VideoProjector><-UUID=00:60:E9:12:34:56><-Make=Optoma>
        <-Model=OptomaUHD><-Revision=1.0.0>\\r
roughly every 35 s while "AMX Device Discovery" is on in the projector's
network menu. Optoma uses the MAC address as the UUID.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import ipaddress
import logging
import re
import socket
import struct

from homeassistant.components import network
from homeassistant.core import HomeAssistant

from .const import (
    AMX_MULTICAST_GROUP,
    AMX_PORT,
    DEFAULT_PORT,
    TELNET_SCAN_CONCURRENCY,
    TELNET_SCAN_MAX_HOSTS,
    TELNET_SCAN_TIMEOUT,
)
from .protocol import OptomaClient, OptomaError, Request

_LOGGER = logging.getLogger(__name__)

_AMX_FIELD = re.compile(r"<-?([^=<>]+)=([^<>]*)>")


@dataclass(frozen=True)
class FoundProjector:
    """A projector found on the network."""

    host: str
    mac: str | None
    model: str | None
    source: str  # "amx" or "telnet"
    projector_id: str | None = None  # only if the AMX beacon carries one


def format_mac(mac: str) -> str:
    """Normalise a MAC to lowercase colon form; return input if it isn't one."""
    digits = re.sub(r"[^0-9a-fA-F]", "", mac)
    if len(digits) != 12:
        return mac
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2)).lower()


def parse_amx_beacon(data: bytes) -> dict[str, str] | None:
    """Return the beacon's fields, or None if it isn't an AMX beacon."""
    text = data.replace(b"\x00", b"").decode("ascii", "replace").strip()
    if not text.startswith("AMXB"):
        return None
    return {key.strip(): value.strip() for key, value in _AMX_FIELD.findall(text)}


# Optoma's beacon (firmware seen so far) has no projector-ID field; accept a
# few plausible names in case other models or firmware add one.
_ID_KEYS = {"id", "projectorid", "pjid", "deviceid"}


def beacon_projector_id(fields: dict[str, str]) -> str | None:
    """Projector ID (00-99) from a beacon, if present."""
    for key, value in fields.items():
        if re.sub(r"[^a-z]", "", key.lower()) in _ID_KEYS and value.strip().isdigit():
            number = int(value.strip())
            if 0 <= number <= 99:
                return f"{number:02d}"
    return None


def is_optoma_beacon(fields: dict[str, str]) -> bool:
    """Optoma projector beacon?"""
    return fields.get("Make", "").lower() == "optoma"


class _AmxProtocol(asyncio.DatagramProtocol):
    def __init__(self, callback: Callable[[FoundProjector], None]) -> None:
        self._callback = callback

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        fields = parse_amx_beacon(data)
        if fields is None or not is_optoma_beacon(fields):
            return
        uuid = fields.get("UUID", "")
        self._callback(
            FoundProjector(
                host=addr[0],
                mac=format_mac(uuid) if uuid else None,
                model=fields.get("Model"),
                source="amx",
                projector_id=beacon_projector_id(fields),
            )
        )


class AmxListener:
    """Listens for Optoma AMX beacons until stopped."""

    def __init__(self, callback: Callable[[FoundProjector], None]) -> None:
        """Store the callback, called in the event loop for every beacon."""
        self._callback = callback
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        """Join the AMX multicast group."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", AMX_PORT))
        mreq = struct.pack(
            "4s4s", socket.inet_aton(AMX_MULTICAST_GROUP), socket.inet_aton("0.0.0.0")
        )
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _AmxProtocol(self._callback), sock=sock
        )

    def stop(self) -> None:
        """Leave the group and close the socket."""
        if self._transport is not None:
            self._transport.close()
            self._transport = None


async def amx_discover(timeout: float) -> list[FoundProjector]:
    """Listen up to `timeout` seconds; return as soon as one projector is seen."""
    found: dict[str, FoundProjector] = {}
    first = asyncio.Event()

    def on_beacon(projector: FoundProjector) -> None:
        found[projector.mac or projector.host] = projector
        first.set()

    listener = AmxListener(on_beacon)
    try:
        await listener.start()
    except OSError as err:
        _LOGGER.warning("Cannot listen for AMX beacons: %s", err)
        return []
    try:
        await asyncio.wait_for(first.wait(), timeout)
        # Beacons from several projectors are not synchronised; a short grace
        # period picks up any that arrive together.
        await asyncio.sleep(1)
    except TimeoutError:
        pass
    finally:
        listener.stop()
    return list(found.values())


async def probe(host: str, port: int = DEFAULT_PORT) -> FoundProjector | None:
    """Ask a host for its MAC and model over telnet; None if not an Optoma."""
    client = OptomaClient(host, port)
    try:
        model, mac = await client.run([Request("151", 1), Request("555", 1)])
    except OptomaError:
        return None
    if isinstance(model, Exception):
        return None  # telnet is open but it doesn't speak the Optoma protocol
    return FoundProjector(
        host=host,
        mac=None if isinstance(mac, Exception) else format_mac(mac),
        model=None,
        source="telnet",
    )


async def _port_open(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), TELNET_SCAN_TIMEOUT
        )
    except (OSError, TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def telnet_scan(hass: HomeAssistant) -> list[FoundProjector]:
    """Scan Home Assistant's IPv4 networks for an Optoma telnet port."""
    hosts: list[str] = []
    for adapter in await network.async_get_adapters(hass):
        if not adapter["enabled"]:
            continue
        for ipv4 in adapter["ipv4"]:
            net = ipaddress.ip_network(
                f"{ipv4['address']}/{ipv4['network_prefix']}", strict=False
            )
            if net.is_loopback or net.num_addresses > TELNET_SCAN_MAX_HOSTS + 2:
                net = ipaddress.ip_network(f"{ipv4['address']}/24", strict=False)
            own = ipv4["address"]
            hosts.extend(str(ip) for ip in net.hosts() if str(ip) != own)

    semaphore = asyncio.Semaphore(TELNET_SCAN_CONCURRENCY)

    async def check(host: str) -> str | None:
        async with semaphore:
            return host if await _port_open(host, DEFAULT_PORT) else None

    open_hosts = [h for h in await asyncio.gather(*(check(h) for h in hosts)) if h]
    _LOGGER.debug("Telnet open on %s", open_hosts)
    found: list[FoundProjector] = []
    for host in open_hosts:  # probe one at a time; projectors allow one session
        if (projector := await probe(host)) is not None:
            found.append(projector)
    return found
