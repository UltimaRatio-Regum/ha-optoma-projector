"""Fixtures: a fake Optoma projector behind OptomaClient.run."""

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.optoma_projector.protocol import OptomaCommandError, Request


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let HA load custom_components/."""
    yield


@pytest.fixture(autouse=True)
def no_amx_socket():
    """Tests must not open sockets; keep the background AMX listener closed."""
    with patch(
        "custom_components.optoma_projector.discovery.AmxListener.start",
        AsyncMock(),
    ):
        yield


class FakeProjector:
    """Answers like the ZK507-W: on, HDMI2, Movie, 14930 h."""

    def __init__(self) -> None:
        self.power = "1"
        self.source = "8"
        self.mode = "03"
        self.sent: list[tuple[str, str]] = []
        self.reject_keys: set[str] = set()

    def answer(self, req: Request):
        cmd, param = req.cmd, str(req.param)
        self.sent.append((cmd, param))
        reads = {
            ("124", "1"): self.power,
            ("121", "1"): self.source,
            ("123", "1"): self.mode,
            ("108", "1"): "14930",
            ("151", "1"): "6",
            ("353", "1"): "Q0A0000AAAAAA0000",
            ("555", "1"): "00:60:E9:12:34:56",
            ("150", "1"): f"{self.power}14930{int(self.source):02d}C004{int(self.mode):02d}",
            ("558", "1"): "00",
        }
        if (cmd, param) in reads:
            if self.power == "0" and cmd in ("121", "123"):
                return OptomaCommandError("off")
            return reads[(cmd, param)]
        if cmd == "00":
            self.power = param
            return ""
        if cmd == "12":
            back = {"1": "7", "15": "8", "16": "9"}
            if param not in back:
                return OptomaCommandError("F")
            self.source = back[param]
            return ""
        if cmd == "20":
            self.mode = param
            return ""
        if cmd == "140":
            return OptomaCommandError("F") if param in self.reject_keys else ""
        return OptomaCommandError(f"F {cmd} {param}")


@pytest.fixture
def projector():
    """Patch the client so every batch goes to the fake projector."""
    fake = FakeProjector()

    async def run(self, requests):
        return [fake.answer(r) for r in requests]

    with patch(
        "custom_components.optoma_projector.protocol.OptomaClient.run", run
    ):
        yield fake
