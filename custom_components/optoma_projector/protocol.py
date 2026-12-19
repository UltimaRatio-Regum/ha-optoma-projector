"""Optoma RS-232-over-Telnet protocol client and command library.

Wire format (port 23):
    write: ~<id><cmd> <param>\\r  ->  P | F
    read:  ~<id><cmd> <param>\\r  ->  OK<value> | F
Each reply ends in \\r\\n (an F may carry NUL padding) followed by an
"Optoma_PJ> " prompt; a fresh connection starts with that prompt too.

The projector serves ONE telnet session at a time: a second connection is
accepted but silent, and its commands are answered on the first socket. So
this client never holds the connection open; it connects, runs a batch of
commands and disconnects, which also leaves the port free for other tools
(config-projector.sh, control systems).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)

PROMPT = b"Optoma_PJ>"
CONNECT_TIMEOUT = 5.0
REPLY_TIMEOUT = 6.0  # the MAC address read takes several seconds on some units
BANNER_TIMEOUT = 2.0

LIBRARY_FILE = Path(__file__).parent / "optoma-commands.json"


class OptomaError(Exception):
    """Base error."""


class OptomaConnectionError(OptomaError):
    """Cannot connect, or the projector stopped answering."""


class OptomaCommandError(OptomaError):
    """The projector answered F (unsupported command or value)."""


def normalize(name: str) -> str:
    """Match names like config-projector.sh: case-insensitive, alphanumerics only."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def to_int(value: str) -> int | None:
    """'+05' -> 5, '-12' -> -12, '08' -> 8; None if not an integer."""
    try:
        return int(value.strip())
    except ValueError:
        return None


# ------------------------------------------------------------------ library --


@dataclass(frozen=True)
class EnumValue:
    """One value of an enum setting."""

    label: str
    set: int | None
    read: int | None
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Setting:
    """One entry of optoma-commands.json."""

    name: str
    type: str
    set_cmd: str | None
    get_cmd: str | None
    get_param: int | None
    values: tuple[EnumValue, ...]
    items: dict[str, int]  # info sub-items: normalized label -> param
    raw: dict[str, Any]

    def label_for_read(self, value: str) -> str | None:
        """Enum label whose read code matches a raw read value."""
        number = to_int(value)
        if number is None:
            return None
        for val in self.values:
            if val.read == number:
                return val.label
        return None

    def set_code(self, label: str) -> int | None:
        """Write code for a label (or alias); None if unknown or read-only."""
        wanted = normalize(label)
        for val in self.values:
            if wanted in (normalize(val.label), *(normalize(a) for a in val.aliases)):
                return val.set
        return None

    @property
    def settable_labels(self) -> list[str]:
        """Labels that can be written, in library order."""
        return [val.label for val in self.values if val.set is not None]

    def item_param(self, label: str) -> int | None:
        """Parameter for an info sub-item."""
        return self.items.get(normalize(label))


class CommandLibrary:
    """The Optoma command library shared with config-projector.sh."""

    def __init__(self, data: dict[str, Any]) -> None:
        """Index settings by normalized name and alias."""
        self._by_name: dict[str, Setting] = {}
        for rec in data["settings"]:
            get = rec.get("get") or {}
            values = tuple(
                EnumValue(
                    label=v["label"],
                    set=v.get("set"),
                    read=v.get("read"),
                    aliases=tuple(v.get("aliases", ())),
                )
                for v in rec.get("values", ())
            )
            items: dict[str, int] = {}
            for item in rec.get("items", ()):
                for name in (item["label"], *item.get("aliases", ())):
                    items[normalize(name)] = int(item["param"])
            setting = Setting(
                name=rec["name"],
                type=rec["type"],
                set_cmd=rec.get("set"),
                get_cmd=get.get("cmd"),
                get_param=get.get("param"),
                values=values,
                items=items,
                raw=rec,
            )
            for name in (rec["name"], *rec.get("aliases", ())):
                self._by_name.setdefault(normalize(name), setting)

    @classmethod
    def load(cls, path: Path = LIBRARY_FILE) -> CommandLibrary:
        """Load from disk (blocking; run in an executor)."""
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def __getitem__(self, name: str) -> Setting:
        """Look up a setting by name or alias."""
        try:
            return self._by_name[normalize(name)]
        except KeyError:
            raise KeyError(f"unknown Optoma setting {name!r}") from None


# ------------------------------------------------------------------- client --


@dataclass(frozen=True)
class Request:
    """One command in a batch."""

    cmd: str
    param: int | str


class OptomaClient:
    """Connects per batch; serialises this client's own batches with a lock."""

    def __init__(self, host: str, port: int = 23, projector_id: str = "00") -> None:
        """Store connection details."""
        self.host = host
        self.port = port
        self.projector_id = f"{int(projector_id):02d}"
        self._lock = asyncio.Lock()

    def _line(self, req: Request) -> bytes:
        cmd = req.cmd if len(req.cmd) >= 2 else f"0{req.cmd}"
        return f"~{self.projector_id}{cmd} {req.param}\r".encode("ascii")

    async def run(self, requests: Sequence[Request]) -> list[str | OptomaCommandError]:
        """Run a batch on one connection.

        Returns, per request, the OK value ("" for a P) or an OptomaCommandError
        for an F, so one unsupported read doesn't sink the batch. Raises
        OptomaConnectionError if the connection fails.
        """
        async with self._lock:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), CONNECT_TIMEOUT
                )
            except (OSError, TimeoutError) as err:
                raise OptomaConnectionError(
                    f"cannot connect to {self.host}:{self.port}: {err}"
                ) from err
            try:
                await self._swallow_banner(reader, writer)
                results: list[str | OptomaCommandError] = []
                for req in requests:
                    line = self._line(req)
                    _LOGGER.debug(">> %s", line)
                    writer.write(line)
                    await writer.drain()
                    reply = await self._read_reply(reader)
                    _LOGGER.debug("<< %s", reply)
                    if reply == "F":
                        results.append(
                            OptomaCommandError(f"projector answered F to {line!r}")
                        )
                    elif reply == "P":
                        results.append("")
                    else:
                        results.append(reply[2:])  # strip "OK"
                return results
            except (OSError, TimeoutError) as err:
                raise OptomaConnectionError(f"{self.host}: {err}") from err
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

    async def _swallow_banner(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Wait for the connect prompt; if none arrives, nudge with a CR (answered F)."""
        try:
            await asyncio.wait_for(reader.readuntil(PROMPT), BANNER_TIMEOUT)
        except TimeoutError:
            writer.write(b"\r")
            await writer.drain()
            await self._read_reply(reader)  # answered with F
        except asyncio.IncompleteReadError as err:
            raise OptomaConnectionError("connection closed before prompt") from err

    async def _read_reply(self, reader: asyncio.StreamReader) -> str:
        """Next OK…/P/F line, skipping prompts and unsolicited INFO lines."""
        async with asyncio.timeout(REPLY_TIMEOUT):
            while True:
                try:
                    raw = await reader.readuntil(b"\n")
                except asyncio.IncompleteReadError as err:
                    raise OptomaConnectionError("connection closed") from err
                line = raw.replace(b"\x00", b"").decode("ascii", "replace").strip()
                if ">" in line:
                    line = line.rsplit(">", 1)[1].strip()  # drop "Optoma_PJ> "
                line = line.lstrip("*")  # the MAC reply comes back as "*OK…"
                if line.startswith("OK") or line in ("P", "F"):
                    return line
                if line:
                    _LOGGER.debug("ignoring %r", line)  # e.g. INFO status broadcast

    async def read(self, cmd: str, param: int | str) -> str:
        """Single read; raises OptomaCommandError on F."""
        (result,) = await self.run([Request(cmd, param)])
        if isinstance(result, OptomaCommandError):
            raise result
        return result

    async def write(self, cmd: str, param: int | str) -> None:
        """Single write; raises OptomaCommandError on F."""
        await self.read(cmd, param)


# -------------------------------------------------------------- info string --


@dataclass(frozen=True)
class InfoString:
    """~XX150 1 -> 'a bbbbb cc dddd ee': power, hours, source, firmware, mode."""

    raw: str
    power: bool | None
    hours: int | None
    source_code: str
    firmware: str
    mode_code: str

    @classmethod
    def parse(cls, raw: str) -> InfoString:
        """Split the fixed-width fields; tolerate short strings."""
        raw = raw.strip()
        return cls(
            raw=raw,
            power={"0": False, "1": True}.get(raw[0:1]),
            hours=to_int(raw[1:6]) if len(raw) >= 6 else None,
            source_code=raw[6:8],
            firmware=raw[8:12],
            mode_code=raw[12:14],
        )
