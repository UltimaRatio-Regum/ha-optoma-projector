# Optoma Projector (Telnet) for Home Assistant

A Home Assistant integration that controls Optoma projectors over their
network control port: the RS-232 command set carried over Telnet (port 23).
Everything stays on your LAN; no cloud, no account.

## Installation

In Home Assistant go to **Settings → Marketplace → Add from link**, enter
`UltimaRatio-Regum/ha-optoma-projector`, install, and restart when prompted.

Or copy `custom_components/optoma_projector` into your Home Assistant
`config/custom_components/` folder and restart.

## Projector setup

In the projector's network settings turn on **Telnet** (sometimes listed as
"RS232 by Telnet" or "Control"). For automatic discovery also turn on
**AMX Device Discovery**.

## Adding a projector

**Settings → Devices & services → Add Integration → Optoma Projector (Telnet)**,
then either:

- **Search the network** – listens up to 40 seconds for AMX Device Discovery
  beacons (multicast `239.255.250.250:9131`, sent roughly every 35 seconds).
  Only if none arrive does it scan Home Assistant's local IPv4 networks for an
  open port 23 and ask each host for its model and MAC address.
- **Enter an address** – host, port and projector ID.

Once a projector is set up, a background AMX listener follows IP-address
changes and offers newly seen projectors under **Discovered**. DHCP requests
from MAC addresses starting `00:60:E9` (seen on Optoma network modules) are
checked too. The projector's MAC address is its unique ID everywhere.

### Projector ID

Optoma commands carry a projector ID (`~<id><command> <value>`), set in the
projector's menu and `00` by default; `00` addresses every projector. Setup
reads the configured ID with `~00558 1` (or takes it from the AMX beacon if a
model includes one) and lets you change it.

## Entities

| Entity | Type | Updated |
|---|---|---|
| Power | switch | polled (every 30 s by default; change in the integration's options) |
| Input source | select | polled; unknown while the projector is off |
| Display mode | select | polled; unknown while the projector is off |
| Lamp hours | sensor | at most once an hour |
| Info | sensor | at setup; refresh with `homeassistant.update_entity`. The raw `~XX150 1` string, decoded into power, hours, source, firmware and display mode attributes |
| Model name, Serial number | sensor | at setup |
| Remote key | select | choose a key to send it; the state returns to blank on success or shows `ERROR` |
| Remote | remote | hidden by default; for `remote.send_command` in scripts. Its on/off toggle (every remote entity has one) mirrors Power |

### Coverage and roadmap

These entities cover only a sliver of what the protocol can do. The full
command set (142 settings, 28 of them readable) is documented in
**[docs/COMMANDS.md](docs/COMMANDS.md)**. Support varies by model, so a future
version could auto-configure: at setup, probe each readable command and create
entities only for the ones the projector answers (a projector replies `F` to
commands it doesn't support), with write-only settings offered as buttons or
selects alongside.

Example script step:

```yaml
action: remote.send_command
target:
  entity_id: remote.optoma_4kuhd_remote
data:
  command: [Menu, Down, Enter]
  delay_secs: 0.5
```

Key, source and display-mode names come from the command library
(`custom_components/optoma_projector/optoma-commands.json`) and match
case-insensitively, ignoring punctuation. The selects only offer values the
library has a write code for; a read-only value chosen from the projector's
own menu still shows as the state.

## Things to know

- **One Telnet session at a time.** The projectors tested accept a second
  connection but answer its commands on the first one. The integration
  therefore connects for each poll or command and disconnects immediately, so
  other tools (such as the example script) can share the projector. Don't run
  them in a tight loop while Home Assistant polls.
- **Command support varies by model.** The library merges several Optoma
  protocol documents; a command a model doesn't support is answered with `F`,
  which the integration reports as an error rather than a lost connection.
  Some lists (inputs in particular) include values your model doesn't have.

## Command library

**[docs/COMMANDS.md](docs/COMMANDS.md)** is the full command reference: all
settings with write and read commands, value tables, notes and caveats. It is
generated from `optoma-commands.json` by `scripts/gen_commands_md.py`; rerun
that after editing the JSON (CI fails if the two drift apart).

`optoma-commands.json` describes each setting: write command, read command,
type, and the value tables (write and read codes differ for some settings,
e.g. input source HDMI1 is written as `1` but read back as `7`). Entries
marked `"zk507": "ok"` were verified on a ZK507-W. Corrections and additions
for other models are welcome.

## Command-line example

[`examples/config-projector.sh`](examples/config-projector.sh) uses the same
library to read and change settings from a shell (bash 3.2+, needs `jq`):

```bash
export PROJECTOR_HOST=192.0.2.10
examples/config-projector.sh status
examples/config-projector.sh Source HDMI2
examples/config-projector.sh list picture
examples/config-projector.sh help Mode
```

## Optoma protocol documents

Optoma publishes its RS-232/Telnet command lists per model family. These were
used to build the command library:

- [DS306 / DS309 RS-232 commands](https://optoma.de/uploads/RS232/DS309-RS232-en.pdf)
- [EW628 RS-232 commands](https://www.optoma.co.uk/uploads/RS232/EW628-RS232-en-GB.pdf)
- [ZU510T RS-232 commands](https://optoma.de/uploads/RS232/ZU510T-RS232--.pdf)
- [RS-232 protocol function list (731aa26e)](https://www.optomaeurope.com/ContentStorage/Documents/731aa26e-4842-4414-999a-422879b17cee.pdf)
- [RS-232 protocol function list (471bc1d6)](https://region-resource.optoma.com/products/import/Documents/471bc1d6-63f6-4825-aeef-2414e9cc5f99.pdf)

## Development

```bash
uv venv --python 3.14 .venv
VIRTUAL_ENV=.venv uv pip install pytest-homeassistant-custom-component
.venv/bin/python -m pytest -q
```

Tests run the integration inside Home Assistant against a simulated
projector. GitHub Actions also runs `hassfest` and the HACS validation.

## License

MIT. Optoma is a trademark of its owner; this project is not affiliated with
or endorsed by Optoma.
