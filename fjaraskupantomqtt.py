#!/usr/bin/env python3

# -----------------------------------------------------------------------------------------------------------------------------------------
# fjaraskupantomqtt: a Fjäråskupan cooker hood to MQTT and back, over this machine's own Bluetooth - the only interface the hood has.
#
# Its state is in its adverts, a few a second: read by listening, without connecting to it. What's asked of it connects, reads how it is
# now, sends the command, reads it back until it's so, and lets go some seconds later. Through fjaraskupan, the library Home
# Assistant's own Fjäråskupan integration is built on. (The hood takes one connection at a time: the app's may keep this out, and
# this, for those seconds, the app.)
#
#   <topic>/state      retained, on a change and each refresh: {"address","name","fan":0-8,"light":true|false,"dim":0-100,
#                      "after_cooking":true|false,"after_cooking_fan":0-8,"venting":0-59,"venting_on":true|false,
#                      "grease_filter":"ok|full","carbon_filter":"ok|full|none","rssi","ts"}
#   <topic>/events     each change: {"type":"fan","fan":3,"was":0,"ts"}, "light" (and "dim"), "after_cooking", "venting", "grease_filter",
#                      "carbon_filter"; {"type":"hood","hood":"online|offline"}; {"type":"request","ok":false,"error"} for a refused one
#   <topic>/status     retained: online (the hood is heard) or offline (or this isn't running: its will)
#   <topic>/request    {"id","op",…}, answered on <topic>/response (huustool's protocol, include/huustool_bridge.py):
#                      fan {"speed":0-8} or {"step":1|-1}; light {"on":true|false} and/or {"dim":0-100}; after_cooking
#                      {"mode":"off|auto|manual","speed":1-8}; venting {"minutes":0-59}; filter_reset {"filter":"grease|carbon"};
#                      refresh; ping, describe
#
# Settings: a key=value config file (--config <file>, default fjaraskupantomqtt.cfg), each also a --key value flag:
#   mqtt-server=mqtt://localhost mqtt-client=fjaraskupantomqtt mqtt-topic=fjaraskupan debug=false
#   hood= (its Bluetooth address; the first one heard) bluetooth-adapter= (hci0, say; the default one)
#   refresh=21600 (seconds: its state and status said again, on the clock - UTC 00:00, 06:00, 12:00, 18:00 - changed or not)
#   requests=all (read: what changes the hood refused; none: no requests) mqtt-username= mqtt-password= (the broker's login, if it has one)
# -----------------------------------------------------------------------------------------------------------------------------------------

import asyncio
import json
import logging
import secrets
import signal
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import aiomqtt
from fjaraskupan import (
    COMMAND_AFTERCOOKINGTIMERAUTO,
    COMMAND_AFTERCOOKINGTIMERMANUAL,
    COMMAND_AFTERCOOKINGTIMEROFF,
    COMMAND_LIGHT_ON_OFF,
    COMMAND_RESETCHARCOALFILTER,
    COMMAND_RESETGREASEFILTER,
    COMMAND_STOP_FAN,
    Device,
    device_filter,
)

from include.bluetooth_adverts import Adverts
from include.huustool_bridge import RequestError, Requests

CONFIG_FILE_DEFAULT = "fjaraskupantomqtt.cfg"
FAN_MAX = 8
VENTING_MAX = 59
LOST = 120  # no advert for this long: the hood's gone (its power, or out of reach)
LOOK = 5  # how often that's looked at
REQUEST_TIMEOUT = 30  # a request to the hood, from connecting to its being so
CONFIRM = (0.3, 0.5, 1.0, 1.5, 2.0)  # after a command: read back after each of these, until it's so
LET_GO = 5  # after a command the link is kept this long, for a next one
SETTLE = 2  # adverts from just after a command can be from before it
EVENTS_QUEUED = 1000  # events kept while the broker is away

# -----------------------------------------------------------------------------------------------------------------------------------------
# -----------------------------------------------------------------------------------------------------------------------------------------


def config_load(argv):
    flags, i = {}, 1
    while i < len(argv):
        if argv[i].startswith("--"):
            key = argv[i][2:]
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                flags[key] = argv[i + 1]
                i += 1
            else:
                flags[key] = "true"
        i += 1
    file = flags.pop("config", CONFIG_FILE_DEFAULT)
    config = {}
    try:
        for line in Path(file).read_text().splitlines():
            text = line.strip()
            if text and not text.startswith("#") and "=" in text:
                key, value = text.split("=", 1)
                config[key.strip()] = value.strip()
    except OSError as e:
        print(f"config: could not load '{file}': {e}", file=sys.stderr)
    config.update(flags)
    secret = lambda k: any(w in k for w in ("pass", "token", "secret", "key"))  # in the startup line only as set
    print(f"config: file='{file}', " + ", ".join(f"{k}='{'(set)' if secret(k) and v else v}'" for k, v in config.items()))
    return config


config = config_load(sys.argv)
MQTT_SERVER = config.get("mqtt-server", "mqtt://localhost")
MQTT_CLIENT = config.get("mqtt-client", "fjaraskupantomqtt")
TOPIC = config.get("mqtt-topic", "fjaraskupan")
HOOD = config.get("hood", "").upper()
ADAPTER = config.get("bluetooth-adapter", "")
DEBUG = config.get("debug", "false") in ("true", "1")
REQUESTS = config.get("requests", "all")
REFRESH = max(int(config.get("refresh", "21600")), 60)
MQTT_USERNAME = config.get("mqtt-username", "")
MQTT_PASSWORD = config.get("mqtt-password", "")

logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
logging.getLogger("fjaraskupan").setLevel(logging.DEBUG if DEBUG else logging.WARNING)
log = print


def now():
    return int(time.time())


def number(r, key, low, high):
    value = r.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RequestError(f"{key}: {low}..{high}")
    return value


# -----------------------------------------------------------------------------------------------------------------------------------------
# the hood's state, as it's published
# -----------------------------------------------------------------------------------------------------------------------------------------


def published(state):
    return {
        "fan": state.fan_speed,
        "light": state.light_on,
        "dim": state.dim_level,
        "after_cooking": state.after_cooking_on,
        "after_cooking_fan": state.after_cooking_fan_speed,
        "venting": state.periodic_venting,
        "venting_on": state.periodic_venting_on,
        "grease_filter": "full" if state.grease_filter_full else "ok",
        "carbon_filter": "none" if not state.carbon_filter_available else "full" if state.carbon_filter_full else "ok",
    }


# an event for each of these that changes: with the others that belong to it (the light's level: only while it's on)
EVENTS = {
    "fan": lambda s: {"fan": s["fan"]},
    "light": lambda s: {"light": s["light"], **({"dim": s["dim"]} if s["light"] else {})},
    "after_cooking": lambda s: {"after_cooking": s["after_cooking"], **({"after_cooking_fan": s["after_cooking_fan"]} if s["after_cooking"] else {})},
    "venting": lambda s: {"venting": s["venting"], "venting_on": s["venting_on"]},
    "grease_filter": lambda s: {"grease_filter": s["grease_filter"]},
    "carbon_filter": lambda s: {"carbon_filter": s["carbon_filter"]},
}


class Bridge:
    def __init__(self):
        self.device = None  # the library's: its state, and commands to it
        self.ble = None  # bleak's, from its last advert
        self.name = None
        self.rssi = None
        self.heard_at = None
        self.state = None  # the last published
        self.online = False
        self.quiet_until = 0  # no adverts taken until then: a command's just been sent
        self.busy = asyncio.Lock()
        self.connected_s = None  # how long the last command took to connect
        self.linked_until = 0  # the library lets go of the hood some seconds after a command
        self.events = asyncio.Queue(maxsize=EVENTS_QUEUED)
        self.mqtt = None
        self.tasks = set()
        self.adverts = Adverts(self.heard, ADAPTER, log)
        self.requests = Requests(
            "fjaraskupantomqtt",
            self.publish,
            {
                "refresh": {"help": "the hood read afresh (connecting to it), and published", "run": self.op_refresh},
                "fan": {"args": f"speed (0..{FAN_MAX}; 0: off) or step (1, -1)", "help": "its fan", "write": True, "run": self.op_fan},
                "light": {"args": "on (true, false) and/or dim (0..100)", "help": "its light", "write": True, "run": self.op_light},
                "after_cooking": {"args": f"mode (off, auto, manual), speed (1..{FAN_MAX}; manual's)", "help": "the fan kept on for a while, then off", "write": True, "run": self.op_after_cooking},
                "venting": {"args": f"minutes (0..{VENTING_MAX}; 0: off)", "help": "the fan on low for so many minutes of each hour", "write": True, "run": self.op_venting},
                "filter_reset": {"args": "filter (grease, carbon)", "help": "cleaned, or changed: its 'full' put out", "write": True, "run": self.op_filter_reset},
            },
            REQUESTS,
            ping=self.ping,
            refused=lambda op, error, request: self.event({"type": "request", "ok": False, "error": error, "request": request}),
            log=log,
            debug=DEBUG,
        )

    # ---- publishing

    async def publish(self, subtopic, payload, retain=False):
        if self.mqtt is not None:
            try:
                await self.mqtt.publish(f"{TOPIC}/{subtopic}", payload if isinstance(payload, str) else json.dumps(payload), retain=retain)
            except aiomqtt.MqttError as e:
                log(f"mqtt: publish {subtopic}: {e}")

    def event(self, payload):
        payload = {**payload, "ts": now()}
        if DEBUG:
            log(f"event: {json.dumps(payload)}")
        try:
            self.events.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    async def status(self):
        await self.publish("status", "online" if self.online else "offline", retain=True)

    def full(self):
        return {"address": self.device.address, "name": self.name, **self.state, "rssi": self.rssi, "ts": now()}

    async def say(self):
        if self.state is not None:
            await self.publish("state", self.full(), retain=True)

    def spawn(self, coroutine):
        task = asyncio.get_running_loop().create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---- the hood heard: its state

    def heard(self, device, advertisement):
        if self.device is None:
            if device.address.upper() != HOOD if HOOD else not device_filter(device, advertisement):
                return
            self.device = Device(device.address, disconnect_delay=LET_GO)
        elif device.address != self.device.address:
            return
        self.ble, self.rssi, self.heard_at = device, advertisement.rssi, time.monotonic()
        self.name = advertisement.local_name or device.name or self.name
        if self.busy.locked() or time.monotonic() < self.quiet_until:
            return
        before = self.device.state
        self.device.detection_callback(device, advertisement)
        if self.device.state is before and self.state is None:
            return  # one without its state in it
        self.changed()
        if not self.online:
            self.online = True
            log(f"hood: {self.name or 'the hood'} [{device.address}]: heard ({self.rssi} dBm)")
            self.event({"type": "hood", "hood": "online"})
            self.spawn(self.status())

    def changed(self):
        before, self.state = self.state, published(self.device.state)
        if before == self.state:
            return
        if before is not None:
            for kind, of in EVENTS.items():
                if of(before) != of(self.state):
                    self.event({"type": kind, **of(self.state), "was": before[kind]})
        self.spawn(self.say())

    async def watch(self):  # what no advert says: that they've stopped; and the refresh's beat
        next_refresh = (int(time.time()) // REFRESH + 1) * REFRESH
        while True:
            await asyncio.sleep(LOOK)
            if self.online and not self.busy.locked() and time.monotonic() - self.heard_at > LOST:
                self.online = False
                log(f"hood: not heard for {LOST}s")
                self.event({"type": "hood", "hood": "offline"})
                await self.status()
            if time.time() >= next_refresh:
                next_refresh = (int(time.time()) // REFRESH + 1) * REFRESH
                if self.online:
                    await self.say()
                await self.status()

    # ---- requests

    def ping(self):
        return {"link": {"hood": {"ok": self.online, "address": self.device.address if self.device else HOOD or None, "name": self.name, "rssi": self.rssi, "heard_s": None if self.heard_at is None else int(time.monotonic() - self.heard_at), "connected_s": self.connected_s}, "bluetooth": self.adverts.describe()}}

    # commands: an async function of the connected hood, its state just read. so: what its state is to be, for it to be done
    async def command(self, commands=None, so=None):
        if not self.online:
            raise RequestError("the hood isn't heard" if self.adverts.ok else f"no Bluetooth here ({self.adverts.error or 'nothing heard yet'})")
        async with self.busy:
            begun, read = time.monotonic(), None  # read: the state the hood itself last gave, not what the library takes a command to do
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT), self.device.connect(self.ble) as device:
                    await device.update()
                    read = device.state
                    self.connected_s = round(time.monotonic() - begun, 1)
                    if commands:
                        await commands(device)
                        for wait in CONFIRM:
                            await asyncio.sleep(wait)
                            await device.update()
                            read = device.state
                            if so(read):
                                break
                        else:
                            raise RequestError(f"sent, but the hood hasn't done it: {json.dumps(published(read))}")
            except RequestError:
                raise
            except TimeoutError:
                raise RequestError(f"the hood hasn't answered in {REQUEST_TIMEOUT}s (the app connected to it?)") from None
            except Exception as e:  # noqa: BLE001 - the library's, bleak's, BlueZ's
                raise RequestError(f"the hood couldn't be reached: {type(e).__name__}: {e}") from None
            finally:
                self.quiet_until, self.linked_until = time.monotonic() + SETTLE, time.monotonic() + LET_GO + 0.5
                if read is not None:
                    self.device.state, self.heard_at = read, time.monotonic()
                    self.changed()
        return {k: v for k, v in self.full().items() if k != "ts"}

    async def op_refresh(self, r):
        result = await self.command()
        await self.say()
        return result

    async def op_fan(self, r):
        if ("speed" in r) == ("step" in r):
            raise RequestError(f"speed (0..{FAN_MAX}) or step (1, -1)")
        speed = number(r, "speed", 0, FAN_MAX) if "speed" in r else None
        step = number(r, "step", -FAN_MAX, FAN_MAX) if "step" in r else None

        async def commands(device):
            nonlocal speed
            if speed is None:
                speed = min(max(device.state.fan_speed + step, 0), FAN_MAX)
            if speed != device.state.fan_speed:
                await (device.send_fan_speed(speed) if speed else device.send_command(COMMAND_STOP_FAN))

        return await self.command(commands, lambda s: s.fan_speed == speed)

    async def op_light(self, r):
        if "on" not in r and "dim" not in r:
            raise RequestError("on (true, false) and/or dim (0..100)")
        if "on" in r and not isinstance(r["on"], bool):
            raise RequestError("on: true or false")
        dim = number(r, "dim", 0, 100) if "dim" in r else None
        on = r.get("on", dim != 0)
        if on and dim == 0:
            raise RequestError("on, at dim 0?")

        async def commands(device):  # on and off is one command, a toggle: so only after reading which it is
            if not on:
                await device.send_dim(0)
            elif dim is not None:
                await device.send_dim(dim)
            elif not device.state.light_on:
                await device.send_command(COMMAND_LIGHT_ON_OFF)

        return await self.command(commands, lambda s: s.light_on == on and (not on or dim is None or abs(s.dim_level - dim) <= 1))

    async def op_after_cooking(self, r):
        mode = r.get("mode")
        if mode not in ("off", "auto", "manual"):
            raise RequestError("mode: off, auto, manual")
        speed = number(r, "speed", 1, FAN_MAX) if "speed" in r else None
        if speed and mode != "manual":
            raise RequestError("speed: manual's only")

        async def commands(device):
            if speed:
                await device.send_after_cooking(speed)
            await device.send_command({"off": COMMAND_AFTERCOOKINGTIMEROFF, "auto": COMMAND_AFTERCOOKINGTIMERAUTO, "manual": COMMAND_AFTERCOOKINGTIMERMANUAL}[mode])

        return await self.command(commands, lambda s: s.after_cooking_on == (mode != "off"))

    async def op_venting(self, r):
        minutes = number(r, "minutes", 0, VENTING_MAX)
        return await self.command(lambda device: device.send_periodic_venting(minutes), lambda s: s.periodic_venting == minutes)

    async def op_filter_reset(self, r):
        which = r.get("filter")
        if which not in ("grease", "carbon"):
            raise RequestError("filter: grease or carbon")
        if which == "grease":
            return await self.command(lambda device: device.send_command(COMMAND_RESETGREASEFILTER), lambda s: not s.grease_filter_full)
        return await self.command(lambda device: device.send_command(COMMAND_RESETCHARCOALFILTER), lambda s: not s.carbon_filter_full)

    # ---- MQTT

    async def mqtt_forever(self):
        url = urlparse(MQTT_SERVER if "://" in MQTT_SERVER else f"mqtt://{MQTT_SERVER}")
        will = aiomqtt.Will(f"{TOPIC}/status", "offline", retain=True)
        while True:
            try:
                login = {"username": MQTT_USERNAME, "password": MQTT_PASSWORD} if MQTT_USERNAME else {}
                async with aiomqtt.Client(url.hostname or "localhost", port=url.port or 1883, identifier=f"{MQTT_CLIENT}-{secrets.token_hex(3)}", will=will, **login) as client:
                    self.mqtt = client
                    log(f"mqtt: connected to {MQTT_SERVER}, publishing {TOPIC}/#, " + (f"requests on {TOPIC}/request (requests={REQUESTS})" if self.requests.enabled else "no requests (requests=none)"))
                    if self.requests.enabled:
                        await client.subscribe(f"{TOPIC}/request")
                    await self.status()
                    await self.say()
                    sender = asyncio.create_task(self.send_events())
                    try:
                        async for message in client.messages:
                            if not message.retain:  # one kept by the broker by mistake isn't to turn the fan on at each start
                                self.spawn(self.requests.handle(message.payload.decode(errors="replace")))
                    finally:
                        sender.cancel()
            except aiomqtt.MqttError as e:
                log(f"mqtt: {e}, reconnecting in 5s")
            self.mqtt = None
            await asyncio.sleep(5)

    async def send_events(self):
        while True:
            await self.publish("events", await self.events.get())


async def main():
    log(f"fjaraskupantomqtt: {HOOD or 'the first Fjäråskupan hood heard'}, to {MQTT_SERVER} {TOPIC}/#")
    bridge = Bridge()
    tasks = [asyncio.create_task(t) for t in (bridge.mqtt_forever(), bridge.adverts.forever(), bridge.watch())]
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()
    log("stopping")
    async with asyncio.timeout(REQUEST_TIMEOUT + 5):
        async with bridge.busy:  # a command under way has its end
            bridge.online = False
            await bridge.status()
            await asyncio.sleep(max(0, bridge.linked_until - time.monotonic()))
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
