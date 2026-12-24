# fjaraskupantomqtt

A Fjäråskupan cooker hood to MQTT and back, over Bluetooth, the only interface it has: its fan, light, after-cooking and periodic
venting, and its filters being full, retained, so a subscription gets its state at once and then its changes; and requests to set them.

**Status:** proven against the house's hood (2026-12-24), from the house's console a few metres away (a TP-Link UB600, -78 to -94 dBm):
its state from its adverts, its own buttons seen as they're pressed, the fan set to each of 1..8 and off, the light on and off.

One of a small family of single-purpose *tomqtt bridges (yaletomqtt, plejdtomqtt, p1metertomqtt, ...) that share a config convention.

## How it works

The hood says how it is in its adverts, some a second: reading it is only listening, without connecting. A request connects, reads how it
is now, sends the command, and reads it back until it's done, or says that it wasn't. The link is let go 5 s later. Through
[fjaraskupan](https://github.com/elupus/fjaraskupan), the library that
[Home Assistant's integration](https://www.home-assistant.io/integrations/fjaraskupan) is built on.

- **No pairing** and no key, as that library has it: anyone in reach with the app can set the hood.
- **One connection at a time,** probably: the app's may keep this out for as long as it's open (a request then fails after 30 s), and
  this keeps the app out for some seconds.
- **The light** has one command for both on and off, a toggle: so it's only sent after reading which it is. Turned on at a level, it goes
  to full for a moment first (the hood's own way).

Not affiliated with Fjäråskupan.

## MQTT

| topic | retained | |
|---|---|---|
| `fjaraskupan/state` | yes | on a change, and each `refresh`: `{"address","name","fan":0-8,"light":true,"dim":0-100,"after_cooking":false,"after_cooking_fan":0-8,"venting":0-59,"venting_on":false,"grease_filter":"ok"\|"full","carbon_filter":"ok"\|"full"\|"none","rssi":-58,"ts"}` |
| `fjaraskupan/events` | no | each change - see below |
| `fjaraskupan/status` | yes | `online` (the hood is heard) or `offline` (not for 2 minutes; or this isn't running); again each `refresh` |
| `fjaraskupan/request` | — | `{"id":"…","op":"fan","speed":3}` - see below |
| `fjaraskupan/response` | no | each request's answer: `{"id","op","ok":true,"result":{the state}}` or `{"id","op","ok":false,"error"}` |

`dim` is the light's level, kept while it's off. `venting` is minutes of each hour. `rssi` (dBm) is as it was at the last change.

Events:

```
{"type":"fan","fan":3,"was":0,"ts":…}                         also: after_cooking, venting, grease_filter, carbon_filter
{"type":"light","light":true,"dim":40,"was":false,"ts":…}     a new level too
{"type":"hood","hood":"offline","ts":…}                       not heard any more; or online: heard
{"type":"request","ok":false,"error":"…","request":{…},"ts":…}
```

Requests - the house's huustool protocol (`include/huustool_bridge.py`):

| op | takes | |
|---|---|---|
| `fan` | `speed` (0..8) or `step` (1, -1) | 0: off. A step is from what the fan is then, so three quick ones are three |
| `light` | `on` (true, false) and/or `dim` (0..100) | |
| `after_cooking` | `mode` (`off`, `auto`, `manual`), `speed` (1..8, manual's) | the fan kept on for a while, then off |
| `venting` | `minutes` (0..59) | the fan on low for so many minutes of each hour; 0: off |
| `filter_reset` | `filter` (`grease`, `carbon`) | cleaned, or changed: its "full" put out |
| `refresh` | | the hood read afresh (connecting), published |
| `ping`, `describe` | | the hood (heard, how strongly), the adapter; the ops |

`requests=read` refuses all that change the hood, `requests=none` takes no requests; `all` by default. A request that the broker has
kept (retained) is ignored: it would be done again at each start.

### The tool: `hood`

`hood.js` - `huustool hood <command>`, or on its own, `./hood.js <command>` (after `npm install`):

    hood [status]                       the bridge, its Bluetooth, the hood (heard, how strongly), its filters
    hood state
    hood fan <0-8|up|down|off>
    hood light <on|off|0-100>
    hood aftercooking <off|auto|1-8>
    hood venting <0-59|off>
    hood filter <grease|carbon>
    hood events                         follow what happens, live

## Build and install

Python 3.11 or newer, python3-venv, and BlueZ with an adapter; the dependencies (`requirements.txt`) go in `.venv`.

    make                    # the venv
    make scan               # the hoods heard in 15 s: only listening
    make check              # the tests: nothing real is touched (needs mosquitto)
    make test               # run against the local .cfg, with debug
    make install            # config  -> /etc/default/fjaraskupantomqtt
                            # unit    -> fjaraskupantomqtt.service (enabled, restarted), running from this directory
                            # tool    -> /usr/local/lib/huustool/hood.js (a link)

**Host-specific config convention:** the Makefile installs `fjaraskupantomqtt.<hostname>.cfg` if it exists, otherwise the generic
`fjaraskupantomqtt.cfg`.

**At the hood,** in this order: `make scan` (its address, how strong); `make test`, and its own buttons pressed: does each show; then
`hood fan 1`, `hood fan off`, the light, after cooking (how long it runs, what `auto` does), venting. What to look at: the fan's
highest speed (8 here, as the library's), whether `carbon_filter` is right, and how long a request takes (`ping`: `connected_s`).

Found at the house's hood (2026-12-24): 8 is its highest speed (its own controls' top reads 8, and 1..8 each sound different); a
request takes about 4 s (2 s while the last one's link is still open), 7 s at worst; the speed is set, not stepped (`-Luft-<n>-`), so
`step` is ours. Not tried yet: after cooking, venting, and whether `grease_filter`'s `full` (from the first) is the hood's own light.
The adapter was first beside metal (-94 dBm, adverts still heard): moved, -78 to -86.

## Configuration

A `key=value` config file (`--config <file>`, default `fjaraskupantomqtt.cfg`); each key is also a `--key value` flag.

| key | default | |
|---|---|---|
| `mqtt-server` | `mqtt://localhost` | broker URL |
| `mqtt-client` | `fjaraskupantomqtt` | client id (prefix) |
| `mqtt-topic` | `fjaraskupan` | the topics' prefix |
| `hood` | (none) | the hood's Bluetooth address; without it, the first hood heard |
| `bluetooth-adapter` | (none) | `hci0`, say; BlueZ's default one |
| `refresh` | `21600` | seconds between its state and status said again, changed or not (on the clock; min 60) |
| `requests` | `all` | `all`, `read` (what changes the hood refused), `none` (no requests) |
| `mqtt-username`, `mqtt-password` | (none) | the broker's login, if it has one (in the startup line only as `(set)`) |
| `debug` | `false` | log every event, and the library's own debug |

## License

CC BY-NC-SA 4.0 — see [LICENSE](LICENSE).
