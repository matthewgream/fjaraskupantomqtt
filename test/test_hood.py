#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------------------------------------
# test_hood: fjaraskupantomqtt with a hood that isn't there - on a broker of its own (port 18898), near no real one. The library's own
# code is run: what's made up is the hood at the other end of the link, as that library describes it (its adverts, its commands).
#
#   make check        (some of them: TESTS=light,fan make check)
# -----------------------------------------------------------------------------------------------------------------------------------------

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PORT = 18898
DIR = Path(tempfile.mkdtemp(prefix="hoodtest-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.argv = ["fjaraskupantomqtt.py", "--config", "/dev/null", "--mqtt-server", f"mqtt://127.0.0.1:{PORT}"]

import aiomqtt  # noqa: E402
import fjaraskupan  # noqa: E402
from bleak.backends.device import BLEDevice  # noqa: E402
from bleak.backends.scanner import AdvertisementData  # noqa: E402
from bleak.exc import BleakError  # noqa: E402

import fjaraskupantomqtt as hood_bridge  # noqa: E402

ADDRESS = "AA:BB:CC:DD:EE:02"


class Hood:
    def __init__(self):
        self.fan, self.ac_fan, self.light, self.ac, self.venting, self.venting_on, self.dim = 0, 0, False, False, 0, False, 60
        self.grease, self.carbon, self.has_carbon = False, False, True
        self.near, self.deaf, self.slow, self.links, self.commands = True, False, 0, 0, []

    def advert(self):
        data = b"HOODFJAR" + bytes([self.fan, self.ac_fan, self.light | self.ac << 1 | self.venting_on << 2, self.grease | self.carbon << 1 | self.has_carbon << 2, 0, self.dim, self.venting])
        return AdvertisementData("COOKERHOOD_FJAR", {int.from_bytes(data[:2], "little"): data[2:]}, {}, [], None, -58, ())

    def read(self):
        return bytearray(f"1234{self.fan}{'L' if self.light else ' '}{'N' if self.ac else ' '}{'C' if self.has_carbon else ' '}{'F' if self.grease else ' '}{'K' if self.carbon else ' '}{self.dim:03d}{self.venting:02d}".encode())

    def write(self, data):
        assert data[:4] == b"1234" and len(data) == 12, data
        c = data[4:].decode()
        self.commands.append(c)
        if self.deaf:
            return
        if c.startswith("-Luft-"):
            self.fan = int(c[6])
        elif c == "Luft-Aus":
            self.fan = 0
        elif c == "Kochfeld":
            self.light = not self.light
            self.dim = 100 if self.light else self.dim
        elif c.startswith("-Dim"):
            self.dim = int(c[4:7])
        elif c.startswith("Period"):
            self.venting = int(c[6:8])
            self.venting_on = self.venting > 0
        elif c.startswith("Nachla-"):
            self.ac_fan = int(c[7])
        elif c in ("Nachlauf", "NachlAut"):
            self.ac = True
        elif c == "NachlAus":
            self.ac = False
        elif c == "ResFett-":
            self.grease = False
        elif c == "ResKohle":
            self.carbon = False
        else:
            raise AssertionError(c)


class Link:
    def __init__(self):
        self.hood = hood  # its own: let go of some seconds after, when the next test may have begun
        hood.links += 1

    async def __aexit__(self, *a):
        self.hood.links -= 1

    async def clear_cache(self):
        pass

    async def disconnect(self):
        self.hood.links -= 1

    async def read_gatt_char(self, uuid):
        await asyncio.sleep(0.01)
        if not hood.near:
            raise BleakError("disconnected")
        return hood.read()

    async def write_gatt_char(self, uuid, data, response):
        await asyncio.sleep(0.01)
        hood.write(data)


async def establish_connection(kind, device, name):
    await asyncio.sleep(hood.slow or 0.02)
    if not hood.near:
        raise BleakError("failed to connect")
    return Link()


fjaraskupan.establish_connection = establish_connection
hood_bridge.LOST, hood_bridge.LOOK, hood_bridge.SETTLE, hood_bridge.LET_GO, hood_bridge.REQUEST_TIMEOUT = 1.5, 0.2, 0.3, 0.5, 3
hood_bridge.CONFIRM = (0.05, 0.1, 0.2)


class Run:
    def __init__(self, requests="all"):
        global hood
        hood = Hood()
        hood_bridge.REQUESTS = requests
        self.messages, self.n, self.output = [], 0, []
        hood_bridge.log = lambda *a: self.output.append(" ".join(map(str, a)))

    async def __aenter__(self):
        async with aiomqtt.Client("127.0.0.1", PORT) as c:
            for t in ("state", "status", "request"):
                await c.publish(f"fjaraskupan/{t}", "", retain=True)
        self.watcher = asyncio.create_task(self.watch())
        await asyncio.sleep(0.2)
        self.bridge = hood_bridge.Bridge()
        self.tasks = [asyncio.create_task(t) for t in (self.bridge.mqtt_forever(), self.bridge.watch(), self.radio())]
        return self

    async def __aexit__(self, *error):
        for t in [*self.tasks, self.watcher]:
            t.cancel()
        await asyncio.gather(*self.tasks, self.watcher, return_exceptions=True)
        if error[0]:
            print("\n".join(self.output), file=sys.stderr)
            for m in self.messages[-20:]:
                print("   ", *m, file=sys.stderr)

    async def radio(self):
        device, other = BLEDevice(ADDRESS, "COOKERHOOD_FJAR", None), BLEDevice("11:22:33:44:55:66", "a neighbour's", None)
        self.bridge.adverts.ok = True
        while True:
            self.bridge.adverts._advert(other, AdvertisementData("a neighbour's", {76: b"\x01\x02"}, {}, [], None, -80, ()))
            if hood.near:
                self.bridge.adverts._advert(device, hood.advert())
            await asyncio.sleep(0.05)

    async def watch(self):
        async with aiomqtt.Client("127.0.0.1", PORT) as c:
            await c.subscribe("fjaraskupan/#")
            async for m in c.messages:
                text = m.payload.decode()
                if text:
                    with contextlib.suppress(ValueError):
                        text = json.loads(text)
                    self.messages.append((str(m.topic).split("/")[1], text))

    def last(self, topic):
        return next((p for t, p in reversed(self.messages) if t == topic), None) or {}

    def events(self, since=0):
        return [{k: v for k, v in p.items() if k != "ts"} for t, p in self.messages[since:] if t == "events"]

    async def until(self, what, seconds=5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if what():
                return True
            await asyncio.sleep(0.02)
        return False

    async def ready(self):
        check(await self.until(lambda: self.last("status") == "online" and self.last("state") and self.events()), "heard")

    async def request(self, op, **args):
        self.n += 1
        async with aiomqtt.Client("127.0.0.1", PORT) as c:
            await c.publish("fjaraskupan/request", json.dumps({"id": self.n, "op": op, **args}))
        found = lambda: next((p for t, p in self.messages if t == "response" and p.get("id") == self.n), None)
        check(await self.until(found, 8), f"{op}: an answer")
        return found()


def check(ok, what):
    assert ok, what


async def test_listened_to():
    """its state, its changes and its going: without one connection"""
    async with Run() as r:
        await r.ready()
        s = {k: v for k, v in r.last("state").items() if k not in ("ts", "rssi")}
        check(s == {"address": ADDRESS, "name": "COOKERHOOD_FJAR", "fan": 0, "light": False, "dim": 60, "after_cooking": False, "after_cooking_fan": 0, "venting": 0, "venting_on": False, "grease_filter": "ok", "carbon_filter": "ok"}, f"its state: {s}")
        n = len(r.messages)
        hood.fan = 3  # its own buttons
        check(await r.until(lambda: r.last("state")["fan"] == 3), "the fan")
        hood.grease = True
        check(await r.until(lambda: r.last("state")["grease_filter"] == "full"), "the filter")
        check(r.events(n) == [{"type": "fan", "fan": 3, "was": 0}, {"type": "grease_filter", "grease_filter": "full", "was": "ok"}], f"an event each: {r.events(n)}")
        await asyncio.sleep(0.5)
        check(len([1 for t, _ in r.messages[n:] if t == "state"]) == 2, "said on a change alone")
        hood.near = False
        check(await r.until(lambda: r.last("status") == "offline"), "gone")
        hood.near = True
        check(await r.until(lambda: r.last("status") == "online"), "and back")
        check(hood.links == 0 and hood.commands == [], "nothing sent")


async def test_fan():
    async with Run() as r:
        await r.ready()
        n = len(r.messages)
        a = await r.request("fan", speed=4)
        check(a["ok"] and a["result"]["fan"] == 4 and hood.fan == 4, f"4: {a}")
        a = await r.request("fan", step=1)
        check(a["ok"] and hood.fan == 5, "one more")
        hood.fan = 8
        a = await r.request("fan", step=1)
        check(a["ok"] and hood.fan == 8, "no more than it has")
        a = await r.request("fan", speed=0)
        check(a["ok"] and hood.fan == 0 and hood.commands[-1] == "Luft-Aus", "off")
        sent = len(hood.commands)
        a = await r.request("fan", speed=0)
        check(a["ok"] and len(hood.commands) == sent, "already so: nothing sent")
        check([e["fan"] for e in r.events(n) if e["type"] == "fan"] == [4, 5, 8, 0], f"events: {r.events(n)}")
        check(await r.until(lambda: hood.links == 0), "let go")


async def test_light():
    """one command both turns it on and off: sent only when it's the other way"""
    async with Run() as r:
        await r.ready()
        for args, on, dim in (({"on": True}, True, 100), ({"on": True}, True, 100), ({"dim": 40}, True, 40), ({"on": False}, False, None), ({"on": False}, False, None), ({"dim": 25}, True, 25), ({"dim": 0}, False, None), ({"on": True, "dim": 70}, True, 70)):
            a = await r.request("light", **args)
            check(a["ok"] and hood.light == on and (dim is None or hood.dim == dim), f"{args}: {a}")
        hood.light = False  # by its own button, not heard of yet: read before the command
        a = await r.request("light", on=False)
        check(a["ok"] and hood.light is False, "not turned on by 'off'")


async def test_the_rest():
    async with Run() as r:
        hood.grease = hood.carbon = True
        await r.ready()
        check((await r.request("after_cooking", mode="manual", speed=2))["ok"] and hood.ac and hood.ac_fan == 2, "after cooking")
        check((await r.request("after_cooking", mode="off"))["ok"] and not hood.ac, "off")
        check((await r.request("after_cooking", mode="auto"))["ok"] and hood.ac, "auto")
        check((await r.request("venting", minutes=10))["ok"] and hood.venting == 10, "venting")
        check((await r.request("venting", minutes=0))["ok"] and hood.venting == 0, "off")
        check((await r.request("filter_reset", filter="grease"))["ok"] and not hood.grease and hood.carbon, "the one filter")
        check((await r.request("filter_reset", filter="carbon"))["ok"] and not hood.carbon, "the other")
        check((await r.request("refresh"))["ok"], "refresh")
        check(await r.until(lambda: r.last("state")["carbon_filter"] == "ok" and r.last("state")["venting_on"] is False), f"published: {r.last('state')}")


async def test_refused():
    async with Run() as r:
        await r.ready()
        for op, args in (("fan", {}), ("fan", {"speed": 9}), ("fan", {"speed": True}), ("fan", {"speed": "3"}), ("fan", {"speed": 1, "step": 1}), ("light", {}), ("light", {"on": "yes"}), ("light", {"dim": 101}), ("light", {"on": True, "dim": 0}), ("after_cooking", {"mode": "x"}), ("after_cooking", {"mode": "auto", "speed": 2}), ("venting", {"minutes": 60}), ("filter_reset", {"filter": "all"}), ("boil", {})):
            check(not (await r.request(op, **args))["ok"], f"{op} {args}")
        check(hood.commands == [] and hood.links == 0, "nothing sent")
    async with Run(requests="read") as r:
        await r.ready()
        check(not (await r.request("fan", speed=1))["ok"] and (await r.request("refresh"))["ok"], "read: no writes")


async def test_not_done():
    """a hood that takes a command and doesn't do it: said so, and its state as it is, not as asked"""
    async with Run() as r:
        await r.ready()
        n = len(r.messages)
        hood.deaf = True
        a = await r.request("fan", speed=5)
        check(not a["ok"] and "hasn't done it" in a["error"], f"{a}")
        check(r.last("state")["fan"] == 0 and not [e for e in r.events(n) if e["type"] == "fan"], "not published as done")


async def test_not_reached():
    async with Run() as r:
        await r.ready()
        hood.slow = 10  # the app has it
        a = await r.request("fan", speed=5)
        check(not a["ok"] and "hasn't answered" in a["error"], f"{a}")
        hood.slow = 0
        check((await r.request("fan", speed=5))["ok"], "and then it's free")
        hood.near = False
        check(await r.until(lambda: r.last("status") == "offline"), "gone")
        a = await r.request("fan", speed=1)
        check(not a["ok"] and "isn't heard" in a["error"], f"{a}")


async def test_one_at_a_time():
    async with Run() as r:
        await r.ready()
        async with aiomqtt.Client("127.0.0.1", PORT) as c:
            for i in range(3):  # three taps on [fan +]
                await c.publish("fjaraskupan/request", json.dumps({"id": f"s{i}", "op": "fan", "step": 1}))
        check(await r.until(lambda: len([1 for t, p in r.messages if t == "response"]) == 3), "three answers")
        check(hood.fan == 3, f"three steps: {hood.fan}")


async def test_a_kept_request():
    """one left on the broker, retained by mistake, isn't done at each start"""
    async with Run() as r:
        await r.ready()
    async with aiomqtt.Client("127.0.0.1", PORT) as c:
        await c.publish("fjaraskupan/request", json.dumps({"op": "fan", "speed": 8}), retain=True)
    bridge = hood_bridge.Bridge()
    task = asyncio.create_task(bridge.mqtt_forever())
    bridge.requests.handle = lambda text: check(False, "taken")
    await asyncio.sleep(0.6)
    check(not task.done() and not bridge.tasks and hood.commands == [], "not taken")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def main():
    conf = DIR / "mosquitto.conf"
    conf.write_text(f"listener {PORT} 127.0.0.1\nallow_anonymous true\npersistence false\n")
    broker = subprocess.Popen(["mosquitto", "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wanted, failed = [a for a in os.environ.get("TESTS", "").split(",") if a], 0
    try:
        await asyncio.sleep(0.7)
        check(broker.poll() is None, f"a broker on {PORT}")
        for name, test in [(n, t) for n, t in globals().items() if n.startswith("test_")]:
            if wanted and not any(a in name for a in wanted):
                continue
            begun = time.monotonic()
            try:
                await test()
                print(f"PASS  {name[5:]}  ({time.monotonic() - begun:.1f}s)", flush=True)
            except AssertionError as e:
                failed += 1
                print(f"FAIL  {name[5:]}: {e}", flush=True)
    finally:
        broker.terminate()
        broker.wait()
        subprocess.run(["rm", "-rf", str(DIR)], check=False)
    print("all passed" if not failed else f"{failed} failed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
