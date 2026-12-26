"""Runs Hearth's lab scenarios (testing/scenarios/*.yaml) against the lab's Home Assistant and writes JUnit XML and
summary.json (docs/testing.md).

    python -m testing.scenarios [--junit PATH] [--only NAME ...] [--again NAME ...] [--list]

A scenario is YAML: name, description, and steps. Each step is one key:

    call:   {service: hearth.explain, data: {...}, response: true, save: ex, error: false}   # retried while reloading
                                                  # (may_fail: true: an error is saved, not a failure: a restart)
    ws:     {msg: {type: hearth/config/set, ...}, save: name, error: false}   # retried while Hearth reloads
    state:  {entity: sensor.x, save: name}
    wait:   {entity: sensor.x, state: "on", attribute: name, equals: value, timeout: 120}
    expect: {value: $ex.allowed, equals: false}   # or not_equals, in, contains, is_null, not_null, truthy, falsy,
                                                  # at_least, at_most, json_contains, json_lacks, exists
    fake:   {path: /control/fail, json: {...}, save: name}       # the household fake; get: true for a GET
                                                                # (query: {from: $mark.count} for its params)
    tv:     {device: labtv001, do: pair|status|video|ask, ...}        # a fake Hearth TV (testing/fakes/hearth_tv.py)
    sleep:  3
    set:    {name: end, value: "@now+120"}                      # saves a value (worked out once)
    skip_if: {value: $today.iso, in: [6, 7]}                    # the rest is skipped (JUnit skipped) when it holds
    use:    kids_family_link                                    # the steps of testing/scenarios/common/<name>.yaml
    eventually: {timeout: 120, every: 5, steps: [...]}          # the steps again until they all pass
    throughout: {seconds: 300, every: 15, steps: [...]}         # the steps pass every time for that long

Saved from the start: $seed, and Home Assistant's own clock: $today.iso (1 Monday .. 7), $today.date, $now.hm.
"@now+90" / "@now-30" in any string is the time that many minutes from now, HH:MM, on Home Assistant's clock.

`$name.path.0.key` reads a saved value. A path that isn't there (a typo, a key gone) fails every test but
`exists: false`, so not_equals, is_null or json_lacks never pass on nothing; elsewhere (a call's data) it fails the
step. "@now+N" stays within today (00:00 to 23:59), never wrapping past midnight. Steps run in order; the first that
fails fails the scenario. The fake
household is reset to LAB_SEED once, before the first scenario: Home Assistant keeps Hearth's state between scenarios,
and a reset under a hold Hearth still has reads to Hearth as a parent's change in the app. Each scenario takes back
what it changed (cleanup).
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time
import traceback
from typing import Any
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import aiohttp
import yaml

from testing.fakes.hearth_tv import FakeTV
from testing.lab_client import Lab

HERE = Path(__file__).resolve().parent
MISSING = object()
CLOCK = re.compile(r"@now([+-]\d+)")


class StepFailed(AssertionError):
    pass


class Skipped(Exception):  # noqa: N818 - a scenario that doesn't apply now, not an error
    pass


def clock(now: datetime, minutes: int) -> str:
    """HH:MM [minutes] from [now], kept within today: a window around now never wraps past midnight."""
    at = max(0, min(23 * 60 + 59, now.hour * 60 + now.minute + minutes))
    return f"{at // 60:02d}:{at % 60:02d}"


def resolve(value: Any, saved: dict[str, Any], missing_ok: bool = False) -> Any:
    """A `$name.path` reference, or the value itself (lists and dicts resolved inside; "@now+N" made a time). A path
    that isn't there is MISSING with [missing_ok] (what `expect` tests), else the step fails."""
    if isinstance(value, str) and "@now" in value and "tz" in saved:
        now = datetime.now(saved["tz"])
        value = CLOCK.sub(lambda m: clock(now, int(m.group(1))), value)
    if isinstance(value, str) and value.startswith("$"):
        name, *path = value[1:].split(".")
        if name not in saved:
            raise StepFailed(f"nothing saved as {name}")
        found = saved[name]
        for part in path:
            if isinstance(found, list) and part.lstrip("-").isdigit():
                index = int(part)
                found = found[index] if -len(found) <= index < len(found) else MISSING
            elif isinstance(found, dict):
                found = found.get(part, MISSING)
            else:
                found = MISSING
            if found is MISSING:
                if missing_ok:
                    return MISSING
                raise StepFailed(f"{value}: nothing there")
        return found
    if isinstance(value, list):
        return [resolve(v, saved) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, saved) for k, v in value.items()}
    return value


def check(actual: Any, spec: dict[str, Any], saved: dict[str, Any], what: str) -> None:
    for test, raw in spec.items():
        if test in ("value", "entity", "state", "attribute", "timeout", "save", "why"):
            continue
        wanted = resolve(raw, saved)
        if test == "exists":
            if (actual is not MISSING) != bool(wanted):
                raise StepFailed(f"{what}: exists {wanted!r}, got {'nothing' if actual is MISSING else repr(actual)}")
            continue
        if actual is MISSING:
            raise StepFailed(f"{what}: nothing there (a typo, or it's gone) for {test} {wanted!r}")
        ok = {
            "equals": lambda: actual == wanted,
            "not_equals": lambda: actual != wanted,
            "in": lambda: actual in wanted,
            "contains": lambda: wanted in actual if actual is not None else False,
            "is_null": lambda: (actual is None) == bool(wanted),
            "not_null": lambda: (actual is not None) == bool(wanted),
            "truthy": lambda: bool(actual) == bool(wanted),
            "falsy": lambda: (not actual) == bool(wanted),
            "at_least": lambda: actual is not None and actual >= wanted,
            "at_most": lambda: actual is not None and actual <= wanted,
            "json_contains": lambda: str(wanted) in json.dumps(actual),
            "json_lacks": lambda: str(wanted) not in json.dumps(actual),
        }.get(test)
        if ok is None:
            raise StepFailed(f"unknown test {test}")
        if not ok():
            # The whole saved answer it came from (hearth.explain's blocked_by, say), so a failure says why
            ref = spec.get("value")
            whole = ""
            if isinstance(ref, str) and ref.startswith("$") and (name := ref[1:].split(".")[0]) in saved:
                whole = f" (${name}: {json.dumps(saved[name], default=str)[:1500]})"
            raise StepFailed(f"{what}: {test} {wanted!r}, got {actual!r}{whole}")


class Runner:
    def __init__(self, lab: Lab, fakes: dict[str, str], seed: int) -> None:
        self.lab = lab
        self.fakes = fakes
        self.seed = seed
        self.tvs: dict[str, FakeTV] = {}
        self.reset_done = False

    @property
    def household(self) -> str:
        return self.fakes.get("hearth-household", "http://127.0.0.1:18100")

    async def fake(self, path: str, body: Any = None, get: bool = False, query: dict | None = None) -> Any:
        assert self.lab.session is not None
        async with self.lab.session.request(
            "GET" if get else "POST", self.household + path, json=None if get else body or {},
            params={k: str(v) for k, v in (query or {}).items()},
        ) as response:
            answer = await response.json(content_type=None)
            if response.status != 200:
                raise StepFailed(f"fake {path}: {response.status} {answer}")
            return answer

    async def run(self, scenario: dict[str, Any]) -> None:
        config = await self.lab.rest("GET", "/api/config")
        tz = ZoneInfo((config[1] or {}).get("time_zone") or "UTC")
        now = datetime.now(tz)
        saved: dict[str, Any] = {
            "seed": self.seed,
            "tz": tz,
            "today": {"iso": now.isoweekday(), "date": now.date().isoformat()},
            "now": {"hm": now.strftime("%H:%M")},
        }
        self.tvs = {}
        if not self.reset_done:
            await self.fake("/control/reset", {"seed": self.seed, "tz": str(tz)})
            self.reset_done = True
        try:
            await self.steps(scenario.get("steps", []), saved)
        except StepFailed:
            await self.evidence(scenario.get("name", "scenario"))
            raise
        finally:
            # What the scenario changed in Home Assistant for the day (a bonus, a pause) is taken back even when it
            # failed, so it can't leak into the next scenario; a cleanup that fails is only logged
            for index, step in enumerate(scenario.get("cleanup", []), 1):
                try:
                    await self.steps([step], saved, f"cleanup{index}.")
                except Exception as err:  # noqa: BLE001
                    print(f"  cleanup {index} failed: {err}")

    async def evidence(self, name: str) -> None:
        """What a failed scenario leaves for the diagnosis, taken before its cleanup and before a later scenario
        restarts Home Assistant: the fake's calls and state, Home Assistant's warnings and every state."""

        async def take(make) -> Any:
            try:
                return await asyncio.wait_for(make(), 20)
            except Exception as err:  # noqa: BLE001 - the rest is still worth having
                return f"{type(err).__name__}: {err}"

        found = {
            "at": datetime.now().astimezone().isoformat(),
            "fake_log": await take(lambda: self.fake("/control/log", get=True)),
            "fake_state": await take(lambda: self.fake("/control/state", get=True)),
            "system_log": await take(lambda: self.lab.command({"type": "system_log/list"})),
            "household": await take(lambda: self.lab.command({"type": "hearth/household"})),
            "states": await take(self.lab.states),
        }
        path = Path(os.environ.get("RESULTS", "testing/results")) / f"failed-{name}-{int(time.time())}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(found, indent=1, default=str), encoding="utf-8")
        print(f"  evidence kept in {path.name}")

    async def steps(self, steps: list[dict[str, Any]], saved: dict[str, Any], where: str = "") -> None:
        for index, step in enumerate(steps, 1):
            (kind, spec), = step.items()
            label = f"{where}{index}"
            try:
                await self.step(kind, spec if spec is not None else {}, saved)
            except Skipped:
                raise
            except StepFailed as err:
                raise StepFailed(f"step {label} ({kind}): {err}") from None
            except Exception as err:  # noqa: BLE001 - any error fails the step, with what it was
                raise StepFailed(f"step {label} ({kind}): {type(err).__name__}: {err}") from err

    async def step(self, kind: str, spec: Any, saved: dict[str, Any]) -> None:
        if kind == "sleep":
            await asyncio.sleep(float(spec))
            return
        if kind == "use":
            common = yaml.safe_load((HERE / "common" / f"{spec}.yaml").read_text(encoding="utf-8"))
            await self.steps(common.get("steps", []), saved, f"{spec}.")
            return
        if kind == "eventually":
            deadline = time.monotonic() + float(spec.get("timeout", 120))
            while True:
                try:
                    await self.steps(spec["steps"], saved, "eventually.")
                    return
                except StepFailed:
                    if time.monotonic() > deadline:
                        raise
                await asyncio.sleep(float(spec.get("every", 5)))
        if kind == "throughout":
            # The steps hold the whole time, checked every so often (a hold that must not let go): the first failure
            # fails the step
            deadline = time.monotonic() + float(spec["seconds"])
            rounds = 0
            while True:
                await self.steps(spec["steps"], saved, f"throughout[{rounds}].")
                rounds += 1
                if time.monotonic() > deadline:
                    return
                await asyncio.sleep(float(spec.get("every", 15)))
        spec = resolve(spec, saved) if kind != "expect" else spec
        if kind == "call":
            try:
                answer = await self.settled(
                    lambda: self.lab.call(spec["service"], spec.get("data"), bool(spec.get("response")))
                )
            except Exception as err:  # noqa: BLE001
                if spec.get("error") or spec.get("may_fail"):
                    saved[spec.get("save", "_")] = str(err)
                    return
                raise
            if spec.get("error"):
                raise StepFailed(f"{spec['service']} didn't fail")
            if "save" in spec:
                saved[spec["save"]] = answer
        elif kind == "ws":
            try:
                answer = await self.command(spec["msg"])
            except Exception as err:  # noqa: BLE001
                if spec.get("error"):
                    saved[spec.get("save", "_")] = str(err)
                    return
                raise
            if spec.get("error"):
                raise StepFailed(f"{spec['msg'].get('type')} didn't fail")
            if "save" in spec:
                saved[spec["save"]] = answer
        elif kind == "state":
            saved[spec["save"]] = await self.lab.state(spec["entity"])
        elif kind == "wait":
            await self.wait(spec, saved)
        elif kind == "expect":
            check(resolve(spec["value"], saved, missing_ok=True), spec, saved, str(spec["value"]))
        elif kind == "fake":
            answer = await self.fake(spec["path"], spec.get("json"), bool(spec.get("get")), spec.get("query"))
            if "save" in spec:
                saved[spec["save"]] = answer
        elif kind == "tv":
            await self.tv(spec, saved)
        elif kind == "set":
            saved[spec["name"]] = spec["value"]
        elif kind == "skip_if":
            try:
                check(spec["value"], {k: v for k, v in spec.items() if k != "value"}, saved, "skip_if")
            except StepFailed:
                return
            raise Skipped(spec.get("why") or f"skipped: {spec}")
        else:
            raise StepFailed(f"unknown step {kind}")

    async def command(self, msg: dict[str, Any]) -> Any:
        return await self.settled(lambda: self.lab.command(msg))

    @staticmethod
    async def settled(make) -> Any:
        """A call or command; while Hearth reloads (every hearth/config/set reloads its entry) it answers
        "not_set_up" / "Hearth isn't set up", so that's tried again for up to a minute."""
        deadline = time.monotonic() + 60
        while True:
            try:
                return await make()
            except Exception as err:  # noqa: BLE001
                text = str(err)
                if ("not_set_up" not in text and "isn't set up" not in text) or time.monotonic() > deadline:
                    raise
            await asyncio.sleep(1)

    async def wait(self, spec: dict[str, Any], saved: dict[str, Any]) -> None:
        deadline = time.monotonic() + float(spec.get("timeout", 120))
        last: Any = None
        while True:
            state = await self.lab.state(spec["entity"])
            if state is not None:
                last = state["attributes"].get(spec["attribute"], MISSING) if "attribute" in spec else state["state"]
                wanted = spec.get("state", spec.get("equals", MISSING))
                try:
                    if wanted is not MISSING:
                        check(last, {"equals": wanted}, saved, spec["entity"])
                    check(last, {k: v for k, v in spec.items() if k not in ("equals",)}, saved, spec["entity"])
                    if "save" in spec:
                        saved[spec["save"]] = state
                    return
                except StepFailed:
                    pass
            if time.monotonic() > deadline:
                shown = "nothing" if last is MISSING else repr(last)
                raise StepFailed(f"{spec['entity']} never matched {spec}; last {shown}")
            await asyncio.sleep(2)

    async def tv(self, spec: dict[str, Any], saved: dict[str, Any]) -> None:
        device = spec["device"]
        tv = self.tvs.get(device)
        if tv is None:
            tv = self.tvs[device] = FakeTV(
                self.lab, device, spec.get("name", device), spec.get("caps"), saved.get("tz")
            )
        action = spec["do"]
        if action == "pair":
            await tv.pair(spec.get("person"))
        elif action == "status":
            answer = await tv.status(spec["profiles"], spec.get("playing"), spec.get("profile"))
            if "save" in spec:
                saved[spec["save"]] = answer
        elif action == "video":
            answer = await tv.video_started(spec["profile"], spec["video"], spec["title"], spec["channel"], spec["channel_id"])
            if "save" in spec:
                saved[spec["save"]] = answer
        elif action == "ask":
            answer = await tv.ask(spec["profile"], spec.get("group", "all"), spec.get("minutes", 15))
            if "save" in spec:
                saved[spec["save"]] = answer
        else:
            raise StepFailed(f"unknown tv action {action}")


def load(only: list[str]) -> list[tuple[Path, dict[str, Any]]]:
    found = []
    for path in sorted(HERE.glob("*.yaml")):
        scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
        if only and path.stem not in only and scenario.get("name") not in only:
            continue
        found.append((path, scenario))
    return found


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m testing.scenarios")
    parser.add_argument("--junit", default=os.path.join(os.environ.get("RESULTS", "testing/results"), "scenarios.xml"))
    parser.add_argument("--only", nargs="*", default=[])
    parser.add_argument("--again", nargs="*", default=[], help="scenarios to run once more after the others, each")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    scenarios = load(args.only)
    for name in args.again:
        scenarios += load([name])
    if args.list:
        for path, scenario in scenarios:
            print(f"{path.stem}: {scenario.get('description', '')}")
        return 0
    fakes = json.loads(os.environ.get("LAB_FAKES") or "{}")
    seed = int(os.environ.get("LAB_SEED") or 1)
    suite = ET.Element("testsuite", name="hearth.scenarios")
    passed = failed = skipped = 0
    first_error: str | None = None
    started = time.monotonic()
    async with Lab() as lab:
        runner = Runner(lab, fakes, seed)
        for path, scenario in scenarios:
            case = ET.SubElement(suite, "testcase", classname="hearth.scenarios", name=path.stem)
            t0 = time.monotonic()
            try:
                await asyncio.wait_for(runner.run(scenario), float(scenario.get("timeout", 300)))
                passed += 1
                print(f"PASS {path.stem}")
            except Skipped as why:
                skipped += 1
                ET.SubElement(case, "skipped", message=str(why))
                print(f"SKIP {path.stem}: {why}")
            except (StepFailed, asyncio.TimeoutError, aiohttp.ClientError) as err:
                failed += 1
                message = str(err) or type(err).__name__
                first_error = first_error or f"{path.stem}: {message}"
                ET.SubElement(case, "failure", message=message[:500]).text = traceback.format_exc()
                print(f"FAIL {path.stem}: {message}")
            case.set("time", f"{time.monotonic() - t0:.1f}")
    suite.set("tests", str(passed + failed))
    suite.set("failures", str(failed))
    suite.set("skipped", str(skipped))
    suite.set("time", f"{time.monotonic() - started:.1f}")
    Path(args.junit).parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(args.junit, encoding="utf-8", xml_declaration=True)
    summary = Path(args.junit).parent / "summary.json"
    summary.write_text(
        json.dumps({"passed": passed, "failed": failed, "flaky": 0, "first_error": first_error}), encoding="utf-8"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
