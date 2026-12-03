#!/usr/bin/env python3
"""PadBind: single-action USB gamepad mapping for Linux."""
import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
import glob
import hashlib
import json
import os
from pathlib import Path
import select
import re
import queue
import subprocess
import threading
from types import SimpleNamespace
from controller_catalog import CATALOG, REPOSITORY, load_catalog, validate_record, import_record
import sys
import tempfile
import time

try:
    from evdev import InputDevice, UInput, ecodes as E
    from evdev.uinput import UInputError
except ImportError:
    raise SystemExit("Install dependencies: sudo apt install python3-evdev python3-tk; then use /usr/bin/python3.")

VERSION = "0.11.1"
OUTPUT_SETTLE_SECONDS = 1.0
PROFILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "padbind" / "profile.json"
KEYS = {k: c for k, c in E.ecodes.items() if k.startswith("KEY_") and 0 < c < E.KEY_MAX}
ALIASES = {"ESCAPE": "ESC", "RETURN": "ENTER", "CTRL": "LEFTCTRL", "SHIFT": "LEFTSHIFT", "ALT": "LEFTALT"}
BUTTON_RANGES = ((0x100, 0x109), (0x120, 0x13f), (0x220, 0x223), (0x2c0, 0x2e7))
HATS = {E.ABS_HAT0X, E.ABS_HAT0Y, E.ABS_HAT1X, E.ABS_HAT1Y,
        E.ABS_HAT2X, E.ABS_HAT2Y, E.ABS_HAT3X, E.ABS_HAT3Y}
TRIGGERS = {E.ABS_Z, E.ABS_RZ, E.ABS_GAS, E.ABS_BRAKE, E.ABS_THROTTLE}
STICK_AXES = {E.ABS_X, E.ABS_Y, E.ABS_RX, E.ABS_RY}
AXES = set(range(E.ABS_X, E.ABS_MISC + 1))
DPAD_KEYS = {E.BTN_DPAD_UP: "D-pad Up", E.BTN_DPAD_DOWN: "D-pad Down",
             E.BTN_DPAD_LEFT: "D-pad Left", E.BTN_DPAD_RIGHT: "D-pad Right"}
AXIS_LABELS = {
    (E.ABS_X, -1): "Left stick Left", (E.ABS_X, 1): "Left stick Right",
    (E.ABS_Y, -1): "Left stick Up", (E.ABS_Y, 1): "Left stick Down",
    (E.ABS_RX, -1): "Right stick Left", (E.ABS_RX, 1): "Right stick Right",
    (E.ABS_RY, -1): "Right stick Up", (E.ABS_RY, 1): "Right stick Down",
    (E.ABS_Z, 1): "LT / Left trigger", (E.ABS_RZ, 1): "RT / Right trigger",
}
DIRS = {(E.ABS_HAT0X, -1): "D-pad Left", (E.ABS_HAT0X, 1): "D-pad Right",
        (E.ABS_HAT0Y, -1): "D-pad Up", (E.ABS_HAT0Y, 1): "D-pad Down"}

def gamepad_button(code):
    return any(lo <= code <= hi for lo, hi in BUTTON_RANGES)

def button(code):
    # A source can use any EV_KEY code advertised by the selected gamepad.
    return 0 < code <= E.KEY_MAX

def source_id(kind, code, direction=0):
    return f"{kind}:{code}:{direction}"


def parse_source(src):
    if not isinstance(src, str) or not re.fullmatch(r"[0-9]+:[0-9]+:-?[0-9]+(?::[0-9a-f]{12})?", src):
        raise ValueError("Invalid input source.")
    return tuple(map(int, src.split(":")[:3]))


def qualified_source(src, interface):
    return f"{src}:{interface}" if interface else src


DPAD_CANDIDATES = tuple(
    (source_id(E.EV_ABS, axis, direction), source_id(E.EV_KEY, button))
    for axis, direction, button in (
        (E.ABS_HAT0Y, -1, E.BTN_DPAD_UP), (E.ABS_HAT0Y, 1, E.BTN_DPAD_DOWN),
        (E.ABS_HAT0X, -1, E.BTN_DPAD_LEFT), (E.ABS_HAT0X, 1, E.BTN_DPAD_RIGHT)))

def label(src):
    kind, code, direction = parse_source(src)
    if kind == E.EV_KEY:
        return DPAD_KEYS.get(code, f"Button {code}")
    return DIRS.get((code, direction)) or AXIS_LABELS.get((code, direction)) or (f"{E.ABS.get(code, code)} {'+' if direction > 0 else '-'}")

def key_name(raw):
    raw = raw.strip().upper().removeprefix("KEY_")
    value = "KEY_" + ALIASES.get(raw, raw)
    if value not in KEYS:
        raise ValueError("Choose one keyboard key, e.g. Z, UP, ENTER or LEFTSHIFT.")
    return value

CAPTURE_ALIASES = {
    "BACKSPACE": "BACKSPACE", "ISO_LEFT_TAB": "TAB", "PRIOR": "PAGEUP", "NEXT": "PAGEDOWN",
    "PAGE_UP": "PAGEUP", "PAGE_DOWN": "PAGEDOWN", "CAPS_LOCK": "CAPSLOCK",
    "NUM_LOCK": "NUMLOCK", "SCROLL_LOCK": "SCROLLLOCK", "PRINT": "SYSRQ",
    "SHIFT_L": "LEFTSHIFT", "SHIFT_R": "RIGHTSHIFT",
    "CONTROL_L": "LEFTCTRL", "CONTROL_R": "RIGHTCTRL", "ALT_L": "LEFTALT",
    "ALT_R": "RIGHTALT", "ISO_LEVEL3_SHIFT": "RIGHTALT", "SUPER_L": "LEFTMETA",
    "SUPER_R": "RIGHTMETA", "META_L": "LEFTMETA", "META_R": "RIGHTMETA",
    "BRACKETLEFT": "LEFTBRACE", "BRACKETRIGHT": "RIGHTBRACE", "APOSTROPHE": "APOSTROPHE",
    "QUOTEDBL": "APOSTROPHE", "QUOTELEFT": "GRAVE", "ASCIITILDE": "GRAVE",
    "KANA_LOCK": "KATAKANA", "HENKAN_MODE": "HENKAN", "MUHENKAN": "MUHENKAN",
    "KP_ADD": "KPPLUS", "KP_SUBTRACT": "KPMINUS", "KP_DIVIDE": "KPSLASH",
    "KP_MULTIPLY": "KPASTERISK", "KP_DECIMAL": "KPDOT", "KP_DELETE": "KPDOT",
    "KP_ENTER": "KPENTER", "KP_HOME": "KP7", "KP_UP": "KP8", "KP_PRIOR": "KP9",
    "KP_LEFT": "KP4", "KP_BEGIN": "KP5", "KP_RIGHT": "KP6", "KP_END": "KP1",
    "KP_DOWN": "KP2", "KP_NEXT": "KP3", "KP_INSERT": "KP0",
    "XF86AUDIOMUTE": "MUTE", "XF86AUDIOLOWERVOLUME": "VOLUMEDOWN",
    "XF86AUDIORAISEVOLUME": "VOLUMEUP", "XF86AUDIOPLAY": "PLAYPAUSE",
    "XF86AUDIONEXT": "NEXTSONG", "XF86AUDIOPREV": "PREVIOUSSONG",
}
CAPTURE_ALIASES.update({f"KP_{i}": f"KP{i}" for i in range(10)})
CAPTURE_BY_CODE = {code: name for name, code in sorted(KEYS.items(), key=lambda kv: (-len(kv[0]), kv[0]))
                   if name not in {"KEY_RESERVED", "KEY_UNKNOWN"}}

def capture_key_name(keysym, keycode=None, x11=False):
    """Convert one focused Tk KeyPress, not a global keyboard listener."""
    # On Linux Xorg/Xwayland, capture the actual physical key first. A
    # layout or held Shift can make its keysym name a different key.
    if x11 and isinstance(keycode, int):
        physical = CAPTURE_BY_CODE.get(keycode - 8)
        if physical:
            return physical
    symbol = str(keysym).strip().upper()
    value = "KEY_" + CAPTURE_ALIASES.get(symbol, ALIASES.get(symbol, symbol))
    if value in KEYS and value not in {"KEY_UNKNOWN", "KEY_RESERVED"}:
        return value
    return None


def output_key_label(code):
    return CAPTURE_BY_CODE.get(code, str(code)).removeprefix("KEY_")


def directions(code, info):
    if code in HATS:
        return (-1, 1)
    return (1,) if code in TRIGGERS and info.min >= 0 else (-1, 1)

def axis_direction(code, info, value, previous):
    if code in HATS:
        return (value > 0) - (value < 0)
    if info.max <= info.min:
        return 0
    if directions(code, info) == (1,):
        x = (value - info.min) / (info.max - info.min)
    else:
        middle = (info.min + info.max) / 2
        x = (value - middle) / ((info.max - info.min) / 2)
    if x >= (0.35 if previous == 1 else 0.55):
        return 1
    if x <= (-0.35 if previous == -1 else -0.55):
        return -1
    return 0

@dataclass
class Pad:
    path: str
    name: str
    identity: dict
    sources: tuple
    axes: dict
    members: tuple = ()
    interface: str = ""

    def label(self, src):
        kind, code, direction = parse_source(src)
        if kind == E.EV_KEY and code not in DPAD_KEYS and src in self.sources:
            ordinary = [k for k in self.sources if k.startswith(f"{E.EV_KEY}:")
                        and int(k.split(":")[1]) not in DPAD_KEYS]
            return f"Button {ordinary.index(src) + 1}"
        if len(src.split(":")) == 4:
            return f"{E.ABS.get(code, code)} {direction:+d} · interface {src.split(':')[3]}"
        return label(src)

def pad_info(dev, companion=False):
    if isinstance(dev, ControllerDevice):
        return dev.pad
    if dev.info.bustype != E.BUS_USB or dev.name == VIRTUAL_PAD_NAME:
        return None
    cap = dev.capabilities()
    buttons = sorted({c for c in cap.get(E.EV_KEY, ()) if button(c)})
    # Discover gamepads separately from accepting their input codes. An
    # ordinary keyboard never becomes a controller just by having EV_KEY.
    if not companion and not any(gamepad_button(c) for c in buttons):
        return None
    axes = {c: a for c, a in sorted(cap.get(E.EV_ABS, ())) if c in AXES and a.max > a.min}
    sources = [source_id(E.EV_KEY, c) for c in buttons]
    sources += [source_id(E.EV_ABS, c, s) for c, a in axes.items() for s in directions(c, a)]
    ident = {"vendor": dev.info.vendor, "product": dev.info.product, "name": dev.name,
             "port": dev.phys or "", "serial": dev.uniq or ""}
    return Pad(dev.path, dev.name, ident, tuple(sources), axes)

def usb_parent(path):
    """Use the actual USB device ancestor, never just vendor/product or a hub."""
    node = (Path("/sys/class/input") / Path(path).name / "device").resolve()
    for parent in (node, *node.parents):
        try:
            if "DEVTYPE=usb_device" in (parent / "uevent").read_text().splitlines():
                return str(parent)
        except OSError:
            continue
    return None


def interface_id(dev, pad):
    # phys ends in inputN (USB interface), unlike eventN which changes on reboot.
    material = [dev.phys.rsplit("/", 1)[-1] if dev.phys else "", pad.name,
                list(pad.sources), [(c, a.min, a.max) for c, a in sorted(pad.axes.items())]]
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:12]


def combine_pads(members):
    primary = members[0]
    if len(members) == 1:
        return primary
    sources = list(primary.sources)
    for member in members[1:]:
        sources.extend(qualified_source(src, member.interface) for src in member.sources)
    return Pad(primary.path, primary.name, primary.identity, tuple(sources), primary.axes, tuple(members))


def discover():
    groups, denies = {}, 0
    for path in sorted(glob.glob("/dev/input/event*")):
        bus = Path("/sys/class/input") / Path(path).name / "device/id/bustype"
        try:
            if int(bus.read_text().strip(), 16) != E.BUS_USB:
                continue
        except (OSError, ValueError):
            continue
        try:
            dev = InputDevice(path)
            try:
                candidate = pad_info(dev, companion=True)
                if candidate and candidate.sources:
                    candidate.interface = interface_id(dev, candidate)
                    parent = usb_parent(path)
                    groups.setdefault(parent or path, []).append(candidate)
            finally:
                dev.close()
        except PermissionError:
            denies += 1
        except OSError:
            continue
    pads = []
    for members in groups.values():
        gamepads = [m for m in members if any(gamepad_button(parse_source(src)[1])
                    for src in m.sources if parse_source(src)[0] == E.EV_KEY)]
        if not gamepads:
            continue
        primary = sorted(gamepads, key=lambda m: (-sum(gamepad_button(parse_source(src)[1]) for src in m.sources if parse_source(src)[0] == E.EV_KEY), m.interface))[0]
        # A USB device can contain several gamepad interfaces. Keep every input
        # independent, including duplicate codes on separate interfaces.
        rest = sorted((m for m in members if m is not primary), key=lambda m: m.interface)
        ids = [m.interface for m in members]
        if len(ids) != len(set(ids)):
            # Ambiguous descriptors cannot provide stable profile source IDs.
            pads.extend(gamepads)
        else:
            pads.append(combine_pads([primary, *rest]))
    return pads, denies


class ControllerDevice:
    """One controller's readable event nodes, closed together on any failure."""
    def __init__(self, pad):
        self.devices = []
        self.pad = pad
        try:
            for member in pad.members or (pad,):
                dev = InputDevice(member.path)
                self.devices.append(dev)
                current = pad_info(dev, companion=True)
                if (not current or current.identity != member.identity
                        or current.sources != member.sources
                        or [(c, a.min, a.max) for c, a in current.axes.items()] !=
                           [(c, a.min, a.max) for c, a in member.axes.items()]):
                    raise ValueError("Controller interfaces changed. Click Refresh.")
        except Exception:
            self.close()
            raise

    def close(self):
        for dev in self.devices:
            dev.close()
        self.devices = []

    def read(self, timeout=0):
        for dev in select.select(self.devices, [], [], timeout)[0]:
            index = self.devices.index(dev)
            try:
                for event in dev.read():
                    yield SimpleNamespace(type=event.type, code=event.code, value=event.value, interface_index=index)
            except BlockingIOError:
                continue

    def read_loop(self):
        while True:
            yield from self.read(None)

    def active_keys(self):
        return self.devices[0].active_keys()


def open_controller(pad):
    return ControllerDevice(pad) if pad.members else InputDevice(pad.path)

class InputState:
    def __init__(self, pad, dev=None):
        self.pad = pad
        self.pressed = set()
        self.axis = {c: axis_direction(c, a, a.value, 0) for c, a in pad.axes.items()}
        self.wait_sync = False
        self.children = []
        if pad.members:
            self.children = [InputState(member, dev.devices[i] if dev else None)
                             for i, member in enumerate(pad.members)]
        if dev:
            # A held button at Start/Listen should not inject until re-pressed.
            self.pressed = {source_id(E.EV_KEY, code) for code in dev.active_keys() if source_id(E.EV_KEY, code) in pad.sources}

    def feed(self, event):
        if self.children:
            index = getattr(event, "interface_index", 0)
            member = self.pad.members[index]
            return [(qualified_source(src, member.interface if index else "") if src else None, down)
                    for src, down in self.children[index].feed(event)]
        typ, c, v = event.type, event.code, event.value
        if typ == E.EV_SYN and c == E.SYN_DROPPED:
            self.wait_sync = True
            self.pressed.clear()
            self.axis.clear()
            return [(None, False)]
        if self.wait_sync:
            if typ == E.EV_SYN and c == E.SYN_REPORT:
                self.wait_sync = False
            return []
        if typ == E.EV_KEY and source_id(typ, c) in self.pad.sources and v in (0, 1):
            src = source_id(typ, c)
            if v == 1 and src not in self.pressed:
                self.pressed.add(src)
                return [(src, True)]
            if v == 0 and src in self.pressed:
                self.pressed.remove(src)
                return [(src, False)]
        if typ == E.EV_ABS and c in self.pad.axes:
            old = self.axis.get(c, 0)
            new = axis_direction(c, self.pad.axes[c], v, old)
            self.axis[c] = new
            if new != old:
                return ([(source_id(typ, c, old), False)] if old else []) + (
                    [(source_id(typ, c, new), True)] if new else [])
        return []

class Output:
    def __init__(self, mapping, ui):
        self.mapping = {src: KEYS[key] for src, key in mapping.items()}
        self.ui, self.active, self.count = ui, {}, Counter()

    def apply(self, transitions):
        emitted = []
        for src, down in transitions:
            if src is None:
                self.release()
            elif down and src in self.mapping and src not in self.active:
                code = self.mapping[src]
                self.active[src] = code
                self.count[code] += 1
                if self.count[code] == 1:
                    self.ui.write(E.EV_KEY, code, 1)
                    emitted.append((code, 1))
            elif not down and src in self.active:
                code = self.active.pop(src)
                self.count[code] -= 1
                if not self.count[code]:
                    del self.count[code]
                    self.ui.write(E.EV_KEY, code, 0)
                    emitted.append((code, 0))
        if emitted:
            self.ui.syn()
        return emitted

    def release(self):
        if self.count:
            for code in self.count:
                self.ui.write(E.EV_KEY, code, 0)
            self.ui.syn()
        self.count.clear()
        self.active.clear()

    def close(self):
        try:
            self.release()
        finally:
            self.ui.close()

class LiveTest:
    """Controller feedback is always available; actual output is opt-in."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.held, self.flash_until = set(), {}
        self.last = self.last_output = self.pending = None
        self.previous_tap = {}
        self.quiet_until_release = set()

    def commit(self, src):
        if src == self.pending:
            self.pending = None
        self.previous_tap.pop(src, None)
        self.flash_until.pop(src, None)
        if src in self.held:
            self.quiet_until_release.add(src)

    def cancel_pending(self):
        self.pending = None
        self.previous_tap.clear()

    def feed(self, src, down, now, output=None, emitted=(), bindable=True):
        if src is None:
            self.reset()
            return False
        latched = False
        if down:
            if src in self.held:
                return False
            self.held.add(src)
            if output is None and bindable:
                previous = self.previous_tap.pop(src, None)
                window = 0.72 if is_stick(src) else 0.48
                if previous is not None and 0 <= now - previous <= window:
                    self.pending, latched = src, True
                else:
                    self.previous_tap[src] = now
            self.flash_until[src] = now + 0.18
            self.last = src
            code = output.mapping.get(src) if output else None
            self.last_output = (
                "sent" if (code, 1) in emitted else "already held"
            ) if code is not None else None
        else:
            self.held.discard(src)
            if src in self.quiet_until_release:
                self.quiet_until_release.discard(src)
            else:
                # Make taps visible even if press and release land in one poll.
                self.flash_until[src] = max(self.flash_until.get(src, 0), now + 0.08)
        return latched

    def lit(self, now):
        self.flash_until = {src: expiry for src, expiry in self.flash_until.items() if expiry > now}
        lit = (self.held | self.flash_until.keys()) - self.quiet_until_release
        return frozenset(lit | ({self.pending} if self.pending else set()))

    def readout(self, mapping, mapping_active, describe=label):
        if not self.last:
            return "Press or move a control", "Waiting for input"
        key = mapping.get(self.last)
        if not key:
            return describe(self.last), "Unbound"
        state = self.last_output if mapping_active else "preview"
        return describe(self.last), key.removeprefix("KEY_") + (f" · {state}" if state else "")


def read_profile(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Not a PadBind profile.")
    if not isinstance(data.get("device"), dict) or not isinstance(data.get("mapping"), dict):
        raise ValueError("Invalid device or mappings.")
    for src, key in data["mapping"].items():
        if not isinstance(key, str) or key not in KEYS:
            raise ValueError(f"Unsupported keyboard key: {key!r}")
        try:
            kind, code, direction = parse_source(src)
        except ValueError:
            raise ValueError(f"Invalid controller input: {src!r}") from None
        if (kind, code, direction) not in {(E.EV_KEY, code, 0), (E.EV_ABS, code, 1), (E.EV_ABS, code, -1)}:
            raise ValueError(f"Invalid controller input: {src!r}")
        if kind == E.EV_KEY and not button(code) or kind == E.EV_ABS and code not in AXES:
            raise ValueError(f"Invalid controller input: {src!r}")
        if src.split(":")[:3] != source_id(kind, code, direction).split(":"):
            raise ValueError(f"Invalid controller input: {src!r}")
    return data

def same_model(a, b):
    return all(a.get(k) == b.get(k) for k in ("vendor", "product", "name"))

def resolve(pads, identity):
    model = [p for p in pads if same_model(p.identity, identity)]
    serial = identity.get("serial")
    port = identity.get("port")
    if serial:
        matches = [p for p in model if p.identity["serial"] == serial]
    else:
        matches = [p for p in model if port and p.identity["port"] == port]
        if not matches and len(model) == 1:
            matches = model
    if len(matches) != 1:
        raise ValueError("Saved controller not found or ambiguous. Pick it again and save.")
    return matches[0]

def save_profile(path, pad, mapping):
    save_json(path, {"version": 1, "device": pad.identity, "mapping": mapping})

def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".padbind-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)

VIRTUAL_PAD_NAME = "PadBind filtered controller"


def axis_neutral(code, info):
    if code in HATS:
        return 0
    if directions(code, info) == (1,):
        return info.min
    return (info.min + info.max + 1) // 2


class NativeFilter:
    """Grab just the selected evdev node; replay only unmapped controls."""
    def __init__(self, dev, pad, index=0):
        self.dev, self.pad = dev, pad
        self.interface = pad.interface if index else ""
        cap = dev.capabilities()
        self.keys = set(cap.get(E.EV_KEY, ()))
        self.axes = {c: info for c, info in cap.get(E.EV_ABS, ())
                     if c in pad.axes}
        capabilities = {E.EV_KEY: sorted(self.keys)}
        if self.axes:
            capabilities[E.EV_ABS] = list(self.axes.items())
        name = VIRTUAL_PAD_NAME if not index else f"PadBind controller companion {index}"
        self.ui = UInput(capabilities, name=name, bustype=E.BUS_VIRTUAL,
                         vendor=pad.identity["vendor"], product=pad.identity["product"])
        self.grabbed = self.wait_sync = self.changed = False
        self.held = set()
        self.values = {}
        self.mapping = {}

    def acquire(self, mapping):
        if self.grabbed:
            return True
        # Let the original device deliver releases before we take it over.
        if self.dev.active_keys() or any(
                axis_direction(code, info, self.dev.absinfo(code).value, 0)
                for code, info in self.axes.items()):
            return False
        self.dev.grab()
        self.grabbed = True
        self.mapping = dict(mapping)
        self.reset()
        return True

    def write(self, typ, code, value):
        self.ui.write(typ, code, value)
        self.changed = True

    def flush(self):
        if self.changed:
            self.ui.syn()
            self.changed = False

    def reset(self):
        for code in self.held:
            self.write(E.EV_KEY, code, 0)
        self.held.clear()
        for code, info in self.axes.items():
            neutral = axis_neutral(code, info)
            self.write(E.EV_ABS, code, neutral)
            self.values[code] = neutral
        self.flush()
        self.wait_sync = False

    def feed(self, event):
        if not self.grabbed:
            return
        typ, code, value = event.type, event.code, event.value
        if typ == E.EV_SYN:
            if code == E.SYN_DROPPED:
                self.reset()
                self.wait_sync = True
            elif code == E.SYN_REPORT:
                self.wait_sync = False
                self.flush()
            return
        if self.wait_sync:
            return
        if typ == E.EV_KEY and code in self.keys:
            if qualified_source(source_id(typ, code), self.interface) in self.mapping:
                return
            if value == 1:
                self.held.add(code)
            elif value == 0:
                self.held.discard(code)
            self.write(typ, code, value)
        elif typ == E.EV_ABS and code in self.axes:
            neutral = axis_neutral(code, self.axes[code])
            direction = (value > neutral) - (value < neutral)
            if qualified_source(source_id(typ, code, direction), self.interface) in self.mapping:
                value = neutral
            if self.values.get(code) != value:
                self.values[code] = value
                self.write(typ, code, value)

    def release(self):
        if self.grabbed:
            try:
                self.reset()
            finally:
                self.dev.ungrab()
                self.grabbed = False

    def close(self):
        try:
            self.release()
        finally:
            self.ui.close()


class ControllerFilter:
    """Acquire all interfaces of the selected physical controller or none."""
    def __init__(self, dev, pad):
        self.filters = []
        try:
            for i, (node, member) in enumerate(zip(dev.devices, pad.members)):
                self.filters.append(NativeFilter(node, member, index=i))
        except Exception:
            self.close()
            raise

    @property
    def grabbed(self):
        return all(f.grabbed for f in self.filters)

    def acquire(self, mapping):
        if self.grabbed:
            return True
        try:
            if all(f.acquire(mapping) for f in self.filters):
                return True
        except Exception:
            self.release()
            raise
        self.release()
        return False

    def feed(self, event):
        self.filters[event.interface_index].feed(event)

    def release(self):
        self._all("release")

    def close(self):
        self._all("close")

    def _all(self, method):
        failure = None
        for f in self.filters:
            try:
                getattr(f, method)()
            except OSError as ex:
                failure = ex
        if failure:
            raise failure


def open_filter(dev, pad):
    return ControllerFilter(dev, pad) if isinstance(dev, ControllerDevice) else NativeFilter(dev, pad)


def start_output(mapping, reusable=False):
    if not mapping:
        raise ValueError("Add at least one binding first.")
    # A GUI keyboard stays connected while switching between edit and play.
    # Advertise keyboard keys (not gamepad buttons) for edits made later.
    keyboard = sorted({c for c in KEYS.values() if reusable or c < 0x100}
                      | {KEYS[k] for k in mapping.values()})
    return Output(mapping, UInput({E.EV_KEY: keyboard}, name="PadBind virtual keyboard"))


def focus_mode(focused, enabled, bound):
    if focused:
        return "edit"
    return "play" if enabled and bound else "idle"


def run_profile(path, trace=False, allow_native=False):
    data = read_profile(path)
    pad = resolve(discover()[0], data["device"])
    mapping = {k: v for k, v in data["mapping"].items() if k in pad.sources}
    dev = open_controller(pad)
    out = native = None
    try:
        current = pad_info(dev)
        if not current or current.identity != pad.identity:
            raise ValueError("Controller changed. Try again.")
        out = start_output(mapping)
        if not allow_native:
            native = open_filter(dev, current)
        print("Waiting for Linux to register the virtual inputs…", flush=True)
        time.sleep(OUTPUT_SETTLE_SECONDS)
        if native and not native.acquire(mapping):
            print("Release controller buttons and center sticks to start filtering.", flush=True)
            while not native.acquire(mapping):
                time.sleep(0.05)
        # Discard startup events that the original controller may already
        # have delivered while we were waiting for the grab.
        try:
            for _ in dev.read():
                pass
        except BlockingIOError:
            pass
        state = InputState(current, dev)
        print(f"Mapping {pad.name}. Press Ctrl+C here to stop.", flush=True)
        for event in dev.read_loop():
            if native:
                native.feed(event)
            transitions = state.feed(event)
            emitted = out.apply(transitions)
            if trace:
                presses = [f"{current.label(src)} [{src}]" for src, down in transitions if src and down]
                writes = [output_key_label(code) for code, value in emitted if value == 1]
                if presses:
                    print(f"{', '.join(presses)} → {'keyboard write: ' + ', '.join(writes) if writes else 'no new key'}", flush=True)
    except KeyboardInterrupt:
        return
    finally:
        try:
            if out:
                out.close()
        finally:
            try:
                if native:
                    native.close()
            finally:
                dev.close()

STARTERS = ("Xbox starter", "PlayStation starter")

def starter_mapping(pad, name):
    """Keyboard starter layouts for the inputs the pad actually exposes."""
    if name not in STARTERS:
        raise ValueError("Unknown built-in preset.")
    available = set(pad.sources)
    base = {E.BTN_SOUTH: "Z", E.BTN_EAST: "X", E.BTN_NORTH: "A", E.BTN_WEST: "S",
            E.BTN_TL: "Q", E.BTN_TR: "E", E.BTN_SELECT: "BACKSPACE",
            E.BTN_START: "ENTER"}
    if name == "PlayStation starter":
        base.update({E.BTN_SELECT: "TAB", E.BTN_START: "ENTER", E.BTN_TL: "1", E.BTN_TR: "2"})
    result = {src: key_name(key) for code, key in base.items()
              if (src := source_id(E.EV_KEY, code)) in available}
    for candidates, key in zip(DPAD_CANDIDATES, ("UP", "DOWN", "LEFT", "RIGHT")):
        src = next((c for c in candidates if c in available), None)
        if src:
            result[src] = key_name(key)
    return result

def custom_profile_path(root, name):
    name = name.strip()
    if not name or len(name) > 48 or not all(ch.isalnum() or ch in " _-" for ch in name):
        raise ValueError("Use 1–48 letters, numbers, spaces, hyphens or underscores.")
    return root / f"{name}.json"


def binding_row_height(linespace):
    return max(28, linespace + max(8, round(linespace * 0.36)))

def diagram_hit(tags):
    return next((tag.removeprefix("hotspot:") for tag in tags if tag.startswith("hotspot:")), None)

def is_stick(src):
    kind, code, _ = parse_source(src)
    return kind == E.EV_ABS and code in STICK_AXES

def visible_controls(pad, sticks=True):
    return tuple(src for src in pad.sources if sticks or not is_stick(src)) if pad else ()

def diagram_layout(pad, sticks=True):
    """Return a count-driven schematic, not a guess at the pad's physical labels."""
    sources = visible_controls(pad, sticks)
    available = set(sources)
    items, headings = [], []
    used = set()

    def cross_group(title, cx, cy, candidates):
        offsets = ((0, -28), (0, 28), (-28, 0), (28, 0))
        controls = []
        for (dx, dy), choices in zip(offsets, candidates):
            src = next((c for c in choices if c in available), None)
            if src:
                controls.append((src, cx + dx, cy + dy, 16, 16, "oval"))
                used.add(src)
        if controls:
            headings.append((cx, cy - 56, title))
            items.extend(controls)
        return bool(controls)

    cross_group("D-pad", 87, 121, DPAD_CANDIDATES)
    for name, x, y, ax, ay in (("Left stick", 87, 240, E.ABS_X, E.ABS_Y),
                               ("Right stick", 204, 240, E.ABS_RX, E.ABS_RY)):
        group = tuple((source_id(E.EV_ABS, c, side),)
                      for c, side in ((ay, -1), (ay, 1), (ax, -1), (ax, 1)))
        cross_group(name, x, y, group)

    extras = [c for c in sources if c not in used and c.startswith(f"{E.EV_ABS}:")]
    buttons = [c for c in sources if c not in used and c.startswith(f"{E.EV_KEY}:")]
    if buttons:
        headings.append((393, 65, f"Buttons · {len(buttons)}"))
        for i, src in enumerate(buttons):
            items.append((src, 286 + (i % 5)*51, 106 + (i // 5)*49, 20, 18, "oval"))
    base = max(306, 106 + ((len(buttons)-1)//5)*49 + 38) if buttons else 306
    if extras:
        headings.append((280, base + 3, "Other axes"))
        for i, src in enumerate(extras):
            items.append((src, 57 + (i % 9)*56, base + 41 + (i // 9)*46, 23, 15, "rect"))
        base += 69 + ((len(extras)-1)//9)*46
    return items, headings, base + 37

PICTURE_MODES = ("Detected", "Xbox", "Xbox Pro", "PlayStation", "Switch Pro V", "Custom")
PICTURE_BASES = PICTURE_MODES[:-1]

@dataclass
class PictureLayout:
    mode: str = "Detected"
    base: str = "Detected"
    positions: dict = field(default_factory=dict)
    teaching: dict = field(default_factory=dict)
    position_version: int = 2

    def choose(self, mode):
        if mode not in PICTURE_MODES:
            raise ValueError("Unknown controller picture.")
        if mode == "Custom" and self.mode != "Custom" and not self.positions:
            self.base = self.mode
        self.mode = mode

    @property
    def template(self):
        return self.base if self.mode == "Custom" else self.mode

def layout_device_id(pad):
    ident = pad.identity
    return json.dumps([ident.get(k, "") for k in ("vendor", "product", "name", "serial")],
                      ensure_ascii=False, separators=(",", ":"))

def read_picture_settings(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("devices"), dict):
        raise ValueError("Invalid picture settings file.")
    return data["devices"]

def decode_picture(devices, pad):
    rec = devices.get(layout_device_id(pad), {})
    if not isinstance(rec, dict) or not rec:
        return PictureLayout()
    mode, base = rec.get("mode"), rec.get("base")
    raw = rec.get("positions", {})
    if not isinstance(raw, dict):
        raw = {}
    positions = {}
    for src in pad.sources:
        xy = raw.get(src)
        if (isinstance(xy, list) and len(xy) == 2
                and all(type(n) in (int, float) and 0 <= n <= 10000 for n in xy)):
            positions[src] = tuple(xy)
    taught = rec.get("teaching", {})
    if not isinstance(taught, dict):
        taught = {}
    taught = {slot: src for slot, src in taught.items()
              if isinstance(slot, str) and isinstance(src, str) and src in pad.sources}
    return PictureLayout(mode if mode in PICTURE_MODES else "Detected",
                         base if base in PICTURE_BASES else "Detected", positions, taught,
                         2 if rec.get("position_version") == 2 else 1)

def save_picture(path, devices, pad, layout):
    new = dict(devices)
    new[layout_device_id(pad)] = {"mode": layout.mode, "base": layout.base,
                                  "positions": {src: list(xy) for src, xy in layout.positions.items()},
                                  "teaching": dict(layout.teaching), "position_version": layout.position_version}
    save_json(path, {"version": 1, "devices": new})
    return new

# Seed exact model IDs, then fall back to name and observed controls.
XBOX_PRODUCTS = {0x028e, 0x02d1, 0x02dd, 0x02e3, 0x02ea, 0x0b00, 0x0b12}
PLAYSTATION_PRODUCTS = {0x0268, 0x05c4, 0x09cc, 0x0ba0, 0x0ce6, 0x0df2}

@dataclass(frozen=True)
class LayoutGuess:
    mode: str
    reason: str

def detect_picture(pad):
    if not pad.sources:
        return LayoutGuess("Detected", "no readable controls to identify")
    vendor, product = pad.identity.get("vendor"), pad.identity.get("product")
    name = " ".join((pad.name or "").casefold().split())
    if vendor == 0x045e and product in {0x02e3, 0x0b00}:
        return LayoutGuess("Xbox Pro", "known Xbox Elite USB ID")
    if ("switch pro" in name or "switch-pro" in name) and vendor != 0x057e:
        return LayoutGuess("Switch Pro V", "reported Switch Pro-style name; confirm the physical layout")
    if "elite" in name and ("xbox" in name or "x-box" in name):
        return LayoutGuess("Xbox Pro", "reported Xbox Elite name")
    if vendor == 0x045e and product in XBOX_PRODUCTS:
        return LayoutGuess("Xbox", "known Xbox USB ID")
    if vendor == 0x054c and product in PLAYSTATION_PRODUCTS:
        return LayoutGuess("PlayStation", "known PlayStation USB ID")
    xbox_name = any(s in name for s in ("xbox", "x-box", "x box", "xinput", "x-input"))
    ps_name = any(s in name for s in ("playstation", "dualshock", "dual shock", "dualsense", "dual sense"))
    if xbox_name != ps_name:
        return LayoutGuess("Xbox" if xbox_name else "PlayStation", "reported controller name")
    buttons = {int(src.split(":")[1]) for src in pad.sources if src.startswith(f"{E.EV_KEY}:")}
    axes = set(pad.axes)
    standard = {E.BTN_SOUTH, E.BTN_EAST, E.BTN_NORTH, E.BTN_WEST, E.BTN_TL, E.BTN_TR}
    if standard <= buttons and STICK_AXES <= axes:
        if {E.ABS_HAT0X, E.ABS_HAT0Y, E.ABS_Z, E.ABS_RZ} <= axes and all(
                directions(code, pad.axes[code]) == (1,) for code in (E.ABS_Z, E.ABS_RZ)):
            return LayoutGuess("Xbox", "button, hat and trigger pattern; tentative")
        if set(DPAD_KEYS) <= buttons and not {E.ABS_HAT0X, E.ABS_HAT0Y} <= axes:
            return LayoutGuess("PlayStation", "button and digital D-pad pattern; tentative")
    return LayoutGuess("Detected", "no clear family match; use detected controls")

def controller_report(pad):
    # Deliberately omit serial number, USB port, button presses and keybinds.
    report = {
        "name": pad.name, "vendor": pad.identity.get("vendor"), "product": pad.identity.get("product"),
        "buttons": sorted(int(src.split(":")[1]) for src in pad.sources if src.startswith(f"{E.EV_KEY}:")),
        "axes": [{"code": code, "min": info.min, "max": info.max} for code, info in sorted(pad.axes.items())],
    }
    if pad.members:
        report["interfaces"] = [{"id": member.interface, "primary": index == 0,
                                 "report": controller_report(member)}
                                for index, member in enumerate(pad.members)]
    return report

def controller_signature(report):
    material = json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()

def read_confirmations(path):
    records = {}
    try:
        f = path.open(encoding="utf-8")
    except FileNotFoundError:
        return records
    with f:
        for line in f:
            try:
                row = json.loads(line)
                if (not isinstance(row, dict) or row.get("version") != 1
                        or row.get("first_guess") not in PICTURE_BASES
                        or row.get("confirmed_layout") not in PICTURE_MODES
                        or not isinstance(row.get("signature"), str)
                        or type(row.get("first_try_correct")) is not bool):
                    continue
                records.setdefault(row["signature"], []).append(row)
            except ValueError:
                continue  # Keep earlier confirmations if a line is malformed.
    return records

def confirmed_records(records, pad):
    return records.get(controller_signature(controller_report(pad)), [])

def initial_picture(devices, records, pad):
    # Deliberate per-device picture preferences take precedence over a guess.
    if layout_device_id(pad) in devices:
        return decode_picture(devices, pad)
    known = confirmed_records(records, pad)
    if known:
        choice = known[-1]["confirmed_layout"]
        base = known[-1].get("custom_base")
        if choice == "Custom":
            return PictureLayout("Custom", base if base in PICTURE_BASES else "Detected",
                                 {src: tuple(xy) for src, xy in known[-1].get("positions", {}).items() if src in pad.sources},
                                 {slot: src for slot, src in known[-1].get("teaching", {}).items() if src in pad.sources})
        return PictureLayout(choice, teaching=known[-1].get("teaching", {}))
    shared = load_catalog().get(controller_signature(controller_report(pad)))
    if shared:
        return PictureLayout(shared["confirmed_layout"], shared["custom_base"],
                             {src: tuple(xy) for src, xy in shared["positions"].items() if src in pad.sources},
                             {slot: src for slot, src in shared["teaching"].items() if src in pad.sources})
    return PictureLayout(detect_picture(pad).mode)

def save_confirmation(path, records, pad, picture):
    report = controller_report(pad)
    signature = controller_signature(report)
    history = records.get(signature, [])
    guess = detect_picture(pad)
    first_mode = history[0]["first_guess"] if history else guess.mode
    first_reason = history[0].get("first_reason", "") if history else guess.reason
    row = {
        "version": 1, "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "signature": signature, "device": report, "button_count": len(report["buttons"]),
        "axis_count": len(report["axes"]), "first_guess": first_mode, "first_reason": first_reason,
        "confirmed_layout": picture.mode, "custom_base": picture.base if picture.mode == "Custom" else None,
        "first_try_correct": first_mode == picture.mode,
        "positions": {src: list(xy) for src, xy in picture.positions.items() if src in pad.sources},
        "teaching": {slot: src for slot, src in picture.teaching.items() if src in pad.sources},
    }
    if history:
        previous = history[-1]
        if all(previous.get(k, {}) == row.get(k, {}) for k in ("confirmed_layout", "custom_base", "positions", "teaching")):
            return previous
    path.parent.mkdir(parents=True, exist_ok=True)
    # An append-only log, written only by the explicit confirmation action.
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    records.setdefault(signature, []).append(row)
    return row


def export_controller(path, pad, picture, observed):
    report = controller_report(pad)
    row = validate_record({"version": 1, "signature": controller_signature(report), "device": report,
                          "confirmed_layout": picture.mode, "custom_base": picture.template,
                          "positions": {src: list(xy) for src, xy in picture.positions.items() if src in pad.sources},
                          "teaching": {slot: src for slot, src in picture.teaching.items() if src in pad.sources},
                          "observed_sources": sorted(set(observed) & set(pad.sources))})
    save_json(path, row)
    return row


def submit_controller(path):
    """Publish only an explicit, validated controller contribution via the user's gh login."""
    row = validate_record(json.loads(path.read_text(encoding="utf-8")))
    body = "Tested controller layout submitted by PadBind.\n\n```json\n" + json.dumps(row, ensure_ascii=False, indent=2) + "\n```\n"
    with tempfile.TemporaryDirectory() as directory:
        body_path = Path(directory) / "submission.md"
        body_path.write_text(body, encoding="utf-8")
        result = subprocess.run(["gh", "issue", "create", "--repo", REPOSITORY,
                                 "--title", "Controller layout: " + row["signature"],
                                 "--body-file", str(body_path)], capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "GitHub submission failed. Run gh auth login and retry.")
    return result.stdout.strip()


def template_diagram_layout(pad, sticks, template):
    sources = visible_controls(pad, sticks)
    available, used = set(sources), set()
    items, headings = [], []
    if not pad:
        return items, headings, 340
    is_xbox = template in ("Xbox", "Xbox Pro", "Switch Pro V")
    k = lambda code: source_id(E.EV_KEY, code)
    a = lambda code, side: source_id(E.EV_ABS, code, side)

    def put(candidates, x, y, rx=17, ry=15, kind="oval"):
        src = next((c for c in candidates if c in available and c not in used), None)
        if src is not None:
            items.append((src, x, y, rx, ry, kind))
            used.add(src)
        return bool(src)

    def cross(x, y, candidates, thumb=None):
        for (dx, dy), choices in zip(((0,-29), (0,29), (-29,0), (29,0)), candidates):
            put(choices, x+dx, y+dy, 13, 13)
        if thumb:
            put((thumb,), x, y, 13, 13)

    for x, axis, trigger, shoulder in (
            (120, E.ABS_Z, E.BTN_TL2, E.BTN_TL), (440, E.ABS_RZ, E.BTN_TR2, E.BTN_TR)):
        put((a(axis, 1), k(trigger)), x, 53, 33, 11, "rect")
        put((k(shoulder),), x, 81, 33, 11, "rect")
    cross(*( (170, 230) if is_xbox else (116, 152) ), DPAD_CANDIDATES)
    for x, y, ax, ay, thumb in (
            ((108 if is_xbox else 200), (151 if is_xbox else 232), E.ABS_X, E.ABS_Y, E.BTN_THUMBL),
            (350, 232, E.ABS_RX, E.ABS_RY, E.BTN_THUMBR)):
        cross(x, y, tuple((a(c, side),) for c, side in ((ay,-1),(ay,1),(ax,-1),(ax,1))),
              thumb=k(thumb))
    # Xbox's common xpad reports X as BTN_NORTH and Y as BTN_WEST.
    for code, x, y in (
            (E.BTN_SOUTH, 448, 187), (E.BTN_EAST, 484, 151),
            ((E.BTN_NORTH if is_xbox else E.BTN_WEST), 412, 151),
            ((E.BTN_WEST if is_xbox else E.BTN_NORTH), 448, 115),
            (E.BTN_SELECT, 224, 151), (E.BTN_MODE, 280, 128), (E.BTN_START, 336, 151)):
        if template != "Switch Pro V" or code not in (E.BTN_SELECT, E.BTN_MODE, E.BTN_START):
            put((k(code),), x, y)
    if not is_xbox:
        put((k(E.BTN_TOUCH),), 280, 172, 27, 15, "rect")
    leftovers = [src for src in sources if src not in used]
    if leftovers:
        headings.append((280, 330, "Other detected controls"))
        for i, src in enumerate(leftovers):
            items.append((src, 58 + (i % 9)*55, 365 + (i // 9)*44, 20, 15, "oval"))
    return items, headings, 340 if not leftovers else 405 + ((len(leftovers)-1)//9)*44

def constrain_position(x, y, rx, ry, height, width=560):
    return (round(max(rx+15, min(width-15-rx, x)), 1),
            round(max(39+ry, min(height-26-ry, y)), 1))

@dataclass
class PictureView:
    scale: float
    height: float
    slots: dict
    width: int = 560

    def moved(self, src, x, y, dx, dy):
        _cx, _cy, rx, ry = self.slots[src]
        return constrain_position(x+dx/self.scale, y+dy/self.scale, rx, ry, self.height, self.width)


def shoulder_slots(sources):
    available, used = set(sources), set()
    controls = []
    for x, axis, trigger, shoulder in (
            (87, E.ABS_Z, E.BTN_TL2, E.BTN_TL), (193, E.ABS_RZ, E.BTN_TR2, E.BTN_TR)):
        analog = source_id(E.EV_ABS, axis, 1)
        # A two-sided Z/RZ input is not assumed to be a trigger.
        if source_id(E.EV_ABS, axis, -1) in available:
            analog = None
        src = next((c for c in (analog, source_id(E.EV_KEY, trigger)) if c in available), None)
        if src:
            controls.append((src, x, 39, 24, 10, "rect"))
            used.add(src)
        src = source_id(E.EV_KEY, shoulder)
        if src in available:
            controls.append((src, x, 65, 25, 10, "rect"))
            used.add(src)
    return controls, used

def composite_layout(pad, sticks, template):
    items, headings, front_height = (diagram_layout(pad, sticks) if template == "Detected"
                                    else template_diagram_layout(pad, sticks, template))
    bumpers, shoulder_ids = shoulder_slots(visible_controls(pad, sticks))
    front = [item for item in items if item[0] not in shoulder_ids]
    edge = [(src, x, y+front_height, rx, ry, kind) for src, x, y, rx, ry, kind in bumpers]
    if not any(y > 290 for _, _, y, _, _, _ in front):
        headings = [h for h in headings if h[1] < 295]
        # Keep the existing canvas coordinates for saved face positions.
        front_height = min(front_height, 345)
        edge = [(src, x, y+front_height, rx, ry, kind) for src, x, y, rx, ry, kind in bumpers]
    return front + edge, headings, front_height, front_height + 111

@dataclass(frozen=True)
class PhysicalSlot:
    id: str
    caption: str
    x: int
    y: int
    rx: int = 17
    ry: int = 15
    codes: tuple = ()

def physical_slots(template):
    if template == "Switch Pro V":
        return (
            PhysicalSlot("minus", "−", 203, 235, codes=(E.BTN_SELECT,)),
            PhysicalSlot("turbo", "T", 239, 273),
            PhysicalSlot("home", "Home", 280, 311, codes=(E.BTN_MODE,)),
            PhysicalSlot("capture", "O", 321, 273,
                         codes=tuple(E.ecodes[k] for k in ("KEY_SCREENSHOT", "KEY_SYSRQ", "KEY_RECORD") if k in E.ecodes)),
            PhysicalSlot("plus", "+", 357, 235, codes=(E.BTN_START,)),
            PhysicalSlot("m1", "M1", 660, 305),
            PhysicalSlot("m2", "M2", 1020, 305),
            PhysicalSlot("vibrate", "Vibrate", 757, 305),
            PhysicalSlot("light", "Light", 840, 305),
            PhysicalSlot("wireless", "Wireless", 923, 305),
        )
    if template == "Xbox Pro":
        return tuple(PhysicalSlot(f"p{i}", f"P{i}", x, y, 25, 15)
                     for i, x, y in ((1, 713, 274), (2, 967, 274),
                                     (3, 690, 339), (4, 990, 339)))
    return ()

def slot_sources(pad, picture, sticks=True):
    available = set(visible_controls(pad, sticks))
    slots = physical_slots(picture.template)
    assigned = {}
    used = set()
    for slot in slots:
        src = picture.teaching.get(f"{picture.template}:{slot.id}")
        if src in available and src not in used:
            assigned[slot.id] = src
            used.add(src)
    for slot in slots:
        if slot.id in assigned:
            continue
        for code in slot.codes:
            src = source_id(E.EV_KEY, code)
            if src in available and src not in used:
                assigned[slot.id] = src
                used.add(src)
                break
    return assigned

def teach_picture_slot(pad, picture, slot_id, source):
    template = picture.template
    if source not in pad.sources or not any(slot.id == slot_id for slot in physical_slots(template)):
        raise ValueError("That input or slot is not available on this controller.")
    prefix = template + ":"
    for key in list(picture.teaching):
        if key.startswith(prefix) and picture.teaching[key] == source:
            del picture.teaching[key]
    picture.teaching[prefix + slot_id] = source
    picture.positions.pop(source, None)  # A taught control belongs at this physical slot until dragged again.

WIDE = 1120
FRONT_OFFSET = 125
WIDE_HEIGHT = 495

def wide_layout(pad, sticks, picture):
    template = picture.template
    template_family = "Xbox" if template in ("Xbox Pro", "Switch Pro V") else template
    items, headings, _old_height = (diagram_layout(pad, sticks) if template_family == "Detected"
                                    else template_diagram_layout(pad, sticks, template))
    edges, edge_ids = shoulder_slots(visible_controls(pad, sticks))
    assigned = slot_sources(pad, picture, sticks)
    claimed = set(assigned.values())
    known_slots = physical_slots(template) if pad else ()
    front, extras, headings_out = [], [], []
    for src, x, y, rx, ry, kind in items:
        if src in edge_ids or src in claimed:
            continue
        if y > 285:
            extras.append((src, rx, ry, kind))
        else:
            front.append((src, x, FRONT_OFFSET + y, rx, ry, kind))
    for x, y, text in headings:
        if y <= 280 and any(abs(px-x) <= 135 and 0 <= py-FRONT_OFFSET-y <= 100
                            for _, px, py, *_ in front):
            headings_out.append((x, FRONT_OFFSET + y, text))
    edge = [(src, 420 + x, 19 + y, rx, ry, kind) for src, x, y, rx, ry, kind in edges if src not in claimed]
    placed = [(assigned[slot.id], slot.x, slot.y, slot.rx, slot.ry, "oval")
              for slot in known_slots if slot.id in assigned]
    tail = [(src, 59 + (i % 18)*59, 527 + (i // 18)*43, rx, ry, kind)
            for i, (src, rx, ry, kind) in enumerate(extras)]
    if tail:
        headings_out.append((560, 501, "Other reported controls"))
    total = 555 + ((len(tail)-1)//18)*43 if tail else WIDE_HEIGHT
    return front + edge + placed + tail, headings_out, total, known_slots, assigned

def migrate_picture_positions(pad, picture):
    if picture.position_version == 2:
        return picture
    _, _, old_front, _ = composite_layout(pad, True, picture.template)
    converted = {}
    for src, (x, y) in picture.positions.items():
        if y >= old_front:
            if x < 280:
                converted[src] = (420+x, 19+y-old_front)
            else:
                converted[src] = (560+(x-280)*2, 250+y-old_front)
        else:
            converted[src] = (x, FRONT_OFFSET+y)
    picture.positions = converted
    picture.position_version = 2
    return picture


def draw_controller(canvas, pad, selected, mapping, lit=(), sticks=True, picture=None, learning=None):
    scroll_top = canvas.yview()[0] if hasattr(canvas, "yview") and canvas.yview() else 0
    canvas.delete("all")
    w, h = canvas.winfo_width(), canvas.winfo_height()
    if w < 20 or h < 20:
        return
    picture = picture or PictureLayout()
    if pad:
        migrate_picture_positions(pad, picture)
    items, headings, total, physical, assigned = wide_layout(pad, sticks, picture)
    if picture.mode == "Custom":
        items = [(src, *constrain_position(*picture.positions[src], rx, ry, total, WIDE), rx, ry, kind)
                 if src in picture.positions else (src, x, y, rx, ry, kind)
                 for src, x, y, rx, ry, kind in items]
    scale = min((w-14)/WIDE, max(0.39, (h-8)/total), 1.55)
    ox, oy = (w-WIDE*scale)/2, max(3, (h-total*scale)/2)
    def xy(*coords):
        return [v*scale + (ox if i % 2 == 0 else oy) for i, v in enumerate(coords)]
    def words(x, y, value, color="#b9c9df", size=17, **kw):
        return canvas.create_text(*xy(x,y), text=value, fill=color,
                                  font=("TkDefaultFont",-max(8,round(size*scale)),"bold"), **kw)
    def shape(points, color, dx=0):
        positions = [v+dx if i%2 == 0 else v for i,v in enumerate(points)]
        canvas.create_polygon(*xy(*positions), smooth=True, splinesteps=18, fill=color, outline="#526783",
                              width=max(1,1.8*scale))

    if picture.template == "PlayStation":
        outline = (80,187,150,172,208,189,351,189,411,172,480,187,524,232,550,426,
                   500,475,455,448,418,400,355,390,205,390,142,400,105,448,60,475,10,426,36,232)
    else:
        outline = (86,185,174,177,220,192,340,192,386,177,474,185,523,221,546,333,551,420,
                   517,461,469,451,421,418,369,429,190,429,139,418,91,451,43,461,9,420,14,333,37,221)
    shape(outline, "#202c41")
    shape(outline, "#1b293e", 560)
    canvas.create_rectangle(*xy(788,198,892,252), fill="#182337", outline="#415671",
                            width=max(1,1.3*scale))
    shape((360,60,403,46,478,43,506,63,617,63,646,43,716,46,760,60,784,95,
           747,112,372,112,336,95), "#202c41")
    words(560, 17, "BUMPERS / EDGE", "#a6c9ed", 21)
    words(280, 146, "TOP / FRONT", "#a6c9ed", 21)
    words(840, 146, "BOTTOM / REAR", "#a6c9ed", 21)
    if pad:
        buttons = sum(src.startswith(f"{E.EV_KEY}:") for src in pad.sources)
        words(280, 168, f"{buttons} reported buttons · {sum(len(m.axes) for m in pad.members) if pad.members else len(pad.axes)} axes", "#8fa8c6", 15)
    else:
        words(280, 305, "Connect and select a USB controller", "#a6c9ed", 18)
    if pad and not any(s.x > 560 for s in physical):
        words(840, 345, "Place rear controls here in Custom", "#9cb4d2", 18)
    for x, y, text in headings:
        words(x, y, text, "#a6c9ed", 15)

    by_source = {source: slot for slot in physical if (source := assigned.get(slot.id))}
    def paint_button(x, y, rx, ry, kind, tags, active=False, live=False, key=None):
        fill = "#ffd477" if live else "#1c4945" if key else "#26456a" if active else "#334966"
        outline_color = "#fff0c2" if live else "#65dfba" if key else "#8edaff" if active else "#6682a4"
        create = canvas.create_oval if kind == "oval" else canvas.create_rectangle
        create(*xy(x-rx,y-ry,x+rx,y+ry), fill=fill, outline=outline_color,
               width=max(1,(3 if active or live else 1.3)*scale), tags=tags)
        if key:
            key = key.removeprefix("KEY_")
            key = key if len(key) <= 8 else key[:7] + "…"
            words(x,y,key,"#202c41" if live else "#def8ec",
                  min(17,max(7,round((2*rx-5)/max(1,len(key)*0.62)))), tags=tags)

    for src, x, y, rx, ry, kind in items:
        slot = by_source.get(src)
        tags = (f"hotspot:{src}",) + ((f"physical-slot:{slot.id}",) if slot else ())
        paint_button(x, y, rx, ry, kind, tags, active=src == selected,
                     live=src in lit or (slot is not None and learning == slot.id), key=mapping.get(src))
    canvas.configure(scrollregion=(0,0,w,max(h,round(oy+total*scale+4))))
    if hasattr(canvas, "yview_moveto"):
        canvas.yview_moveto(scroll_top)
    return PictureView(scale,total,{src:(x,y,rx,ry) for src,x,y,rx,ry,_ in items},WIDE)


@dataclass
class ProfileFeedback:
    operation: str
    name: str
    snapshot: dict

    def message(self, mapping):
        count = len(self.snapshot)
        if mapping != self.snapshot:
            return f"{self.operation} {self.name} · current binds have changed"
        if self.operation == "Saved preset":
            return f"Saved preset: {self.name} · {count} binds already active"
        if self.operation == "Saved":
            return f"Saved {self.name} · {count} binds ready"
        return f"Loaded {self.name} · {count} binds active"


def gui(path):
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk
    root = tk.Tk(className="PadBind")
    icon_paths = (Path("/usr/share/icons/hicolor/128x128/apps/padbind.png"),
                  Path(__file__).resolve().parent / "packaging/padbind.png")
    for icon_path in icon_paths:
        if icon_path.is_file():
            try:
                root.iconphoto(True, tk.PhotoImage(master=root, file=str(icon_path)))
                break
            except tk.TclError:
                pass
    root.title(f"PadBind {VERSION} · USB Controller Mapper")
    root.geometry(f"{min(1330, root.winfo_screenwidth()-48)}x{min(790, root.winfo_screenheight()-88)}")
    root.minsize(540, 455)
    font = tkfont.nametofont("TkDefaultFont", root=root)
    ttk.Style(root).configure("Bindings.Treeview", font=font,
                              rowheight=binding_row_height(font.metrics("linespace")))

    class Window:
        def __init__(self):
            self.pad = self.dev = self.state = self.out = self.native = None
            self.mapping, self.pads, self.edits = {}, [], {}
            self.listening = False
            self.capture_target = None
            self.output_ready_at = 0
            self.output_warming = False
            self.focus_state = "idle"
            self.output_error = ""
            self.auto_play = tk.BooleanVar(value=True)
            self.filter_native = tk.BooleanVar(value=True)
            self.x11_capture = root.tk.call("tk", "windowingsystem") == "x11"
            self.status, self.key = tk.StringVar(), tk.StringVar()
            self.profile_label = tk.StringVar()
            self.profile_feedback = None
            self.live = LiveTest()
            self.lights = frozenset()
            self.live_input, self.live_key, self.live_mode = (tk.StringVar() for _ in range(3))
            self.sticks = tk.BooleanVar(value=True)
            self.preset = tk.StringVar(value=STARTERS[0])
            self.custom_dir = path.parent / "profiles"
            self.picture_path = path.parent / "picture-layouts.json"
            self.picture = PictureLayout()
            self.picture_devices, self.picture_error = {}, None
            try:
                self.picture_devices = read_picture_settings(self.picture_path)
            except (OSError, ValueError) as ex:
                self.picture_error = str(ex)
            self.confirm_path = path.parent / "known-controller-layouts.jsonl"
            self.confirmations, self.confirm_error = {}, None
            try:
                self.confirmations = read_confirmations(self.confirm_path)
            except (OSError, ValueError) as ex:
                self.confirm_error = str(ex)
            self.picture_choice = tk.StringVar(value=self.picture.mode)
            self.picture_note = tk.StringVar()
            self.detect_note = tk.StringVar()
            self.view = self.drag = None
            self.learning_slot = None
            self.observed = set()
            self.share_results = queue.Queue()
            self.sharing = False
            b = ttk.Frame(root, padding=14)
            b.pack(fill="both", expand=True)
            b.columnconfigure(0, weight=1)
            b.rowconfigure(3, weight=1)
            ttk.Label(b, text="USB controller", font=("TkDefaultFont", 12, "bold")).grid(row=0, column=0, sticky="w")
            self.combo = ttk.Combobox(b, state="readonly")
            self.combo.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(5, 9))
            self.combo.bind("<<ComboboxSelected>>", lambda e: self.pick(self.combo.current()))
            ttk.Button(b, text="Refresh", command=self.refresh).grid(row=1, column=1, pady=(5, 9), sticky="ew")
            top = ttk.Frame(b)
            top.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 6))
            self.listen_btn = ttk.Button(top, text="Listen once", command=self.listen)
            self.listen_btn.pack(side="left")
            ttk.Checkbutton(top, text="Show stick directions", variable=self.sticks,
                            command=self.toggle_sticks).pack(side="left", padx=6)
            self.cancel_btn = ttk.Button(top, text="Cancel select", command=self.cancel_selection)
            self.cancel_btn.pack(side="right")
            self.panels = ttk.Panedwindow(b, orient="horizontal")
            self.panels.grid(row=3, column=0, columnspan=2, sticky="nsew")
            preview = ttk.Frame(self.panels, padding=(0, 0, 5, 0))
            monitor = ttk.Frame(preview, padding=(8, 5, 8, 7))
            monitor.pack(fill="x")
            ttk.Label(monitor, text="LIVE TEST", font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
            ttk.Label(monitor, textvariable=self.live_input).pack(anchor="w")
            ttk.Label(monitor, textvariable=self.live_key, font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
            ttk.Label(monitor, textvariable=self.live_mode).pack(anchor="w")
            picture_bar = ttk.Frame(preview, padding=(8, 0, 8, 3))
            picture_bar.pack(fill="x")
            ttk.Label(picture_bar, text="Picture:").pack(side="left")
            self.picture_combo = ttk.Combobox(picture_bar, textvariable=self.picture_choice,
                    values=PICTURE_MODES, width=14, state="readonly")
            self.picture_combo.pack(side="left", padx=5)
            self.picture_combo.bind("<<ComboboxSelected>>", self.choose_picture)
            self.confirm_picture_btn = ttk.Button(picture_bar, text="Confirm & share", command=self.confirm_picture)
            self.confirm_picture_btn.pack(side="left", padx=3)
            self.reset_picture_btn = ttk.Button(picture_bar, text="Reset positions", command=self.reset_picture)
            self.reset_picture_btn.pack(side="right")
            ttk.Label(preview, textvariable=self.detect_note, padding=(8, 0, 8, 2)).pack(anchor="w")
            ttk.Label(preview, textvariable=self.picture_note, padding=(8, 0, 8, 5)).pack(anchor="w")
            drawing = ttk.Frame(preview)
            drawing.pack(fill="both", expand=True)
            self.canvas = tk.Canvas(drawing, width=540, height=390, background="#142033",
                                    highlightthickness=0, bd=0, takefocus=True)
            self.canvas.pack(side="left", fill="both", expand=True)
            diagram_scroll = ttk.Scrollbar(drawing, command=self.canvas.yview)
            diagram_scroll.pack(side="right", fill="y")
            self.canvas.configure(yscrollcommand=diagram_scroll.set)
            self.canvas.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-1, "units"))
            self.canvas.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(1, "units"))
            self.canvas.bind("<Configure>", lambda _e: self.redraw())
            self.canvas.bind("<ButtonPress-1>", self.diagram_down)
            self.canvas.bind("<B1-Motion>", self.diagram_drag)
            self.canvas.bind("<ButtonRelease-1>", self.diagram_up)
            self.canvas.bind("<Button-3>", self.diagram_relearn)
            self.canvas.bind("<Motion>", self.diagram_motion)
            self.canvas.bind("<Leave>", lambda _e: self.canvas.configure(cursor=""))
            self.canvas.bind("<KeyPress>", self.record_keyboard_press)
            rows = ttk.Frame(self.panels, padding=(5, 0, 0, 0))
            rows.columnconfigure(0, weight=1)
            rows.rowconfigure(0, weight=1)
            self.panels.add(preview, weight=6)
            self.panels.add(rows, weight=2)
            self.table = ttk.Treeview(rows, columns=("input", "key"), show="headings",
                                      selectmode="browse", height=8, style="Bindings.Treeview")
            self.table.heading("input", text="Controller input")
            self.table.heading("key", text="Key")
            self.table.column("input", width=210, minwidth=100)
            self.table.column("key", width=110, minwidth=75)
            self.table.grid(row=0, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(rows, command=self.table.yview)
            scroll.grid(row=0, column=1, sticky="ns")
            self.table.configure(yscrollcommand=scroll.set)
            self.table.bind("<<TreeviewSelect>>", self.sync_key)
            bar = ttk.Frame(b)
            bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=8)
            ttk.Label(bar, text="Key: ").pack(side="left")
            self.entry = ttk.Combobox(bar, textvariable=self.key, values=sorted(k[4:] for k in KEYS), width=14)
            self.entry.pack(side="left", padx=(0, 6))
            self.entry.bind("<Return>", lambda e: self.bind_key())
            self.capture_btn = ttk.Button(bar, text="Capture key", command=self.toggle_key_capture)
            self.capture_btn.pack(side="left", padx=(0,4))
            ttk.Button(bar, text="Set key", command=self.bind_key).pack(side="left")
            ttk.Button(bar, text="Clear", command=self.clear).pack(side="left", padx=4)
            ttk.Button(bar, text="Save profile", command=self.save).pack(side="right")
            profiles = ttk.Frame(b)
            profiles.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 7))
            ttk.Combobox(profiles, textvariable=self.preset, values=STARTERS,
                         width=18, state="readonly").pack(side="left")
            ttk.Button(profiles, text="Load starter", command=self.load_starter).pack(side="left", padx=4)
            ttk.Button(profiles, text="Load preset", command=self.load_custom).pack(side="left", padx=4)
            ttk.Button(profiles, text="Save preset", command=self.save_custom).pack(side="right")
            self.start_btn = ttk.Checkbutton(b, text="Run when PadBind loses focus",
                                             variable=self.auto_play, command=self.toggle)
            ttk.Label(profiles, textvariable=self.profile_label, wraplength=240).pack(side="right", padx=8)
            self.start_btn.grid(row=6, column=0, sticky="w")
            ttk.Checkbutton(b, text="Block mapped controller input", variable=self.filter_native,
                            command=self.stop).grid(row=6, column=1, sticky="w")
            ttk.Label(b, textvariable=self.status, wraplength=640).grid(row=7, column=0, columnspan=2, sticky="ew", pady=(8, 0))
            root.protocol("WM_DELETE_WINDOW", self.close)
            root.bind("<Escape>", lambda e: self.cancel_selection() if self.can_edit() else None)
            self.refresh()
            root.after(15, self.poll)

        def stop(self):
            self.output_warming = False
            self.output_error = ""
            if self.native:
                native, self.native = self.native, None
                try:
                    native.close()
                except OSError:
                    pass  # Closing the controller FD also releases the grab.
                    if self.dev:
                        self.dev.close()
                        self.dev = self.state = None
                    self.output_error = "Controller connection lost · click Refresh"
            if self.out:
                output, self.out = self.out, None
                try:
                    output.close()
                except OSError:
                    pass
                if not self.output_error:
                    self.status.set("Mapping stopped.")
            self.listening = False
            self.listen_btn.configure(text="Listen once")
            self.entry.configure(state="normal")
            self.cancel_key_capture()
            self.live.last_output = None
            self.live.cancel_pending()
            self.learning_slot = None
            self.lights = self.live.lit(time.monotonic())
            self.update_picture_note()
            self.update_readout()
            self.redraw()

        def close_dev(self):
            if self.pad:
                self.edits[tuple(sorted(self.pad.identity.items()))] = self.mapping.copy()
            self.stop()
            if self.dev:
                self.dev.close()
            self.dev = self.state = self.pad = None
            self.profile_feedback = None
            self.live.reset()
            self.observed.clear()
            self.lights = frozenset()
            self.drag = None

        def close(self):
            self.close_dev()
            root.destroy()

        def refresh(self):
            previous = self.pad.identity if self.pad else None
            self.close_dev()
            self.pads, denied = discover()
            self.combo["values"] = [f"{p.name}  [{p.identity['vendor']:04x}:{p.identity['product']:04x}]  ({Path(p.path).name})" for p in self.pads]
            self.combo.set("")
            if self.pads:
                index = 0
                try:
                    index = self.pads.index(resolve(self.pads, previous or read_profile(path)["device"]))
                except (OSError, ValueError):
                    pass
                self.combo.current(index)
                self.pick(index)
                if denied:
                    self.status.set(self.status.get() + f" {denied} USB input node(s) unreadable; extra controller inputs may be missing.")
            else:
                self.set_picture(PictureLayout())
                self.render()
                self.status.set("No readable USB controller. Plug it in and click Refresh."
                                + (" Some USB input devices denied access." if denied else ""))

        def pick(self, index):
            if index < 0:
                return
            self.close_dev()
            self.mapping = {}
            picked = self.pads[index]
            try:
                self.dev = open_controller(picked)
                self.pad = pad_info(self.dev)
                if not self.pad or self.pad.identity != picked.identity:
                    raise ValueError("Controller changed. Click Refresh.")
                self.state = InputState(self.pad, self.dev)
                self.set_picture(initial_picture(self.picture_devices, self.confirmations, self.pad))
                try:
                    data = read_profile(path)
                    if resolve(self.pads, data["device"]) == picked:
                        self.mapping = {k: v for k, v in data["mapping"].items() if k in self.pad.sources}
                        self.profile_feedback = ProfileFeedback("Loaded", "default profile", self.mapping.copy())
                except (OSError, ValueError):
                    pass
                cached = self.edits.get(tuple(sorted(self.pad.identity.items())))
                if cached is not None:
                    self.mapping = {k: v for k, v in cached.items() if k in self.pad.sources}
                self.status.set("Press to test. Double-press a button or move a direction twice to select it for binding.")
            except (OSError, ValueError) as ex:
                self.close_dev()
                self.set_picture(PictureLayout())
                self.status.set(str(ex))
            self.render()

        def render(self):
            for iid in self.table.get_children():
                self.table.delete(iid)
            if self.pad:
                for src in visible_controls(self.pad, self.sticks.get()):
                    self.table.insert("", "end", iid=src, values=(self.pad.label(src), self.mapping.get(src, "").removeprefix("KEY_")))
            self.key.set("")
            self.update_readout()
            self.redraw()

        def window_focused(self):
            # Tcl-created modal dialogues can own focus without a Tkinter widget.
            return bool(root.tk.call("focus", "-displayof", root._w))

        def can_edit(self):
            return self.window_focused()

        def sending(self):
            return (self.focus_state == "play" and self.out is not None and not self.output_warming
                    and not self.output_error and (not self.filter_native.get()
                                                    or bool(self.native and self.native.grabbed)))

        def update_readout(self):
            self.profile_label.set(self.profile_feedback.message(self.mapping) if self.profile_feedback else
                                   f"{len(self.mapping)} current binds" if self.pad else "")
            observed, output = self.live.readout(self.mapping, self.sending(),
                                                 self.pad.label if self.pad else label)
            tested = f" · tested {len(self.observed)}/{len(self.pad.sources)} inputs" if self.pad else ""
            self.live_input.set(f"Input: {observed}{tested}")
            self.live_key.set(f"Key: {output}")
            if self.output_error:
                mode = self.output_error
            elif not self.pad:
                mode = "Connect a controller to test"
            elif not self.mapping:
                mode = "No bindings yet · output off"
            elif not self.auto_play.get():
                mode = "Output off · auto-run unchecked"
            elif self.focus_state == "play":
                mode = ("Starting virtual inputs…" if self.output_warming else
                        "Running · close PadBind when done" if self.sending() else
                        "Release controller buttons and center sticks to start")
            else:
                mode = "Editing · output paused · switch to your game to play"
            self.live_mode.set(mode)
            title_state = ("Not running" if self.output_error else "Running" if self.sending() else
                           "Editing" if self.focus_state == "edit" else "Output off")
            root.title(f"PadBind {VERSION} · {title_state}")

        def set_picture(self, picture):
            self.picture = migrate_picture_positions(self.pad, picture) if self.pad else picture
            self.picture_choice.set(picture.mode)
            self.drag = None
            self.learning_slot = None
            self.canvas.yview_moveto(0)
            self.update_picture_note()
            self.update_detection_note()

        def update_detection_note(self):
            self.confirm_picture_btn.configure(state="normal" if self.pad else "disabled")
            if not self.pad:
                self.detect_note.set("Connect a controller to check its layout.")
                return
            known = confirmed_records(self.confirmations, self.pad)
            if known:
                record = known[-1]
                outcome = "correct" if record["first_try_correct"] else "corrected"
                self.detect_note.set(f"First guess: {record['first_guess']} · {outcome} → {record['confirmed_layout']}")
            else:
                shared = load_catalog().get(controller_signature(controller_report(self.pad)))
                if shared:
                    self.detect_note.set(f"Community layout: {shared['confirmed_layout']} · exact input report match")
                    return
                guess = detect_picture(self.pad)
                self.detect_note.set(f"First guess: {guess.mode} · {guess.reason}")

        def confirm_picture(self):
            if not self.pad:
                return
            if self.confirm_error:
                self.status.set(f"Could not open the local layout log: {self.confirm_error}")
                return
            if self.sharing:
                return
            if not self.observed:
                self.status.set("Press and test your controller inputs before confirming its layout.")
                return
            if not self.persist_picture():
                return
            try:
                record = save_confirmation(self.confirm_path, self.confirmations, self.pad, self.picture)
                self.update_detection_note()
                target = path.parent / "community-submissions" / (record["signature"] + ".json")
                export_controller(target, self.pad, self.picture, self.observed)
                self.sharing = True
                self.status.set("Layout saved. Submitting controller report and layout to GitHub…")
                def share():
                    try:
                        self.share_results.put("Shared controller layout: " + submit_controller(target))
                    except (OSError, ValueError, subprocess.SubprocessError) as ex:
                        self.share_results.put(f"Saved locally: {target}. Upload failed: {ex}. Install gh and run gh auth login, then retry Confirm & share.")
                threading.Thread(target=share, daemon=True).start()
            except (OSError, ValueError) as ex:
                self.status.set(f"Could not save layout confirmation: {ex}")

        def update_picture_note(self):
            custom = self.picture.mode == "Custom"
            self.reset_picture_btn.configure(state="normal" if custom and self.pad else "disabled")
            if self.learning_slot:
                target = next((s.caption for s in physical_slots(self.picture.template) if s.id == self.learning_slot),
                              self.learning_slot)
                self.picture_note.set(f"Teaching {target} · press the physical control · Esc cancels")
            else:
                self.picture_note.set("Drag to move · right-click a spot to reteach" if custom else
                                      "Only reported inputs shown · Custom: drag to place rear controls"
                                      if physical_slots(self.picture.template) else
                                      "Click to bind · yellow: input · green: mapped")

        def persist_picture(self):
            if not self.pad:
                return False
            if self.picture_error:
                self.status.set(f"Picture settings not saved: {self.picture_error}")
                return False
            try:
                self.picture_devices = save_picture(self.picture_path, self.picture_devices,
                                                    self.pad, self.picture)
                return True
            except (OSError, ValueError) as ex:
                self.status.set(f"Picture settings not saved: {ex}")
                return False

        def choose_picture(self, _event=None):
            self.picture.choose(self.picture_choice.get())
            self.drag = None
            self.learning_slot = None
            self.canvas.yview_moveto(0)
            self.update_picture_note()
            self.update_detection_note()
            self.redraw()
            self.persist_picture()

        def reset_picture(self):
            if self.picture.mode != "Custom" or not self.picture.positions:
                return
            if messagebox.askyesno("Reset picture positions?",
                    "Move the controls back to their starting positions? Your keybinds will stay the same.", parent=root):
                self.picture.positions.clear()
                self.redraw()
                if self.persist_picture():
                    self.status.set("Picture positions reset. Keybinds unchanged.")

        def current_physical_slot(self):
            return next((tag.removeprefix("physical-slot:") for tag in self.canvas.gettags("current")
                         if tag.startswith("physical-slot:")), None)

        def begin_teaching(self, slot):
            if not self.pad or not slot:
                return
            if not self.can_edit():
                self.status.set("Focus PadBind before teaching.")
                return
            self.stop()
            self.learning_slot = slot
            self.update_picture_note()
            self.redraw()
            self.status.set("Press the physical button once. No highlight means no supported event arrived.")

        def diagram_relearn(self, _event):
            self.begin_teaching(self.current_physical_slot())

        def diagram_down(self, event):
            src = diagram_hit(self.canvas.gettags("current"))
            if not src and self.current_physical_slot():
                self.begin_teaching(self.current_physical_slot())
                return
            if self.view and src in self.view.slots:
                x, y, _rx, _ry = self.view.slots[src]
                self.drag = (src, event.x, event.y, x, y, self.view, False)

        def diagram_drag(self, event):
            if not self.drag or self.picture.mode != "Custom":
                return
            src, start_x, start_y, x, y, view, moved = self.drag
            dx, dy = event.x-start_x, event.y-start_y
            if not moved and dx*dx + dy*dy < 36:
                return
            self.picture.positions[src] = view.moved(src, x, y, dx, dy)
            self.drag = (src, start_x, start_y, x, y, view, True)
            self.canvas.configure(cursor="fleur")
            self.redraw()

        def diagram_up(self, event):
            if not self.drag:
                return
            self.diagram_drag(event)
            src, _sx, _sy, _x, _y, _view, moved = self.drag
            self.drag = None
            if moved:
                if self.persist_picture():
                    self.status.set("Custom picture position saved. Keybinds unchanged.")
            else:
                self.select_input(src)
            self.diagram_motion(event)

        def diagram_motion(self, _event):
            if self.drag and self.drag[-1]:
                return
            hit = diagram_hit(self.canvas.gettags("current")) or self.current_physical_slot()
            self.canvas.configure(cursor=("fleur" if self.picture.mode == "Custom" else "hand2")
                                  if hit else "")

        def redraw(self):
            selection = self.table.selection()
            self.view = draw_controller(self.canvas, self.pad, selection[0] if selection else None,
                                        self.mapping, self.lights, self.sticks.get(), self.picture, self.learning_slot)

        def select_input(self, src, capture=False):
            if self.table.exists(src):
                if self.capture_target and self.capture_target != src:
                    self.cancel_key_capture()
                if self.live.pending and self.live.pending != src:
                    self.live.cancel_pending()
                if self.listening:
                    self.listening = False
                    self.listen_btn.configure(text="Listen once")
                self.table.selection_set(src)
                self.table.focus(src)
                self.table.see(src)
                self.sync_key()
                if capture:
                    self.begin_key_capture(src)
                else:
                    self.entry.focus_set()
                    self.entry.selection_range(0, "end")
                    self.status.set(f"{self.pad.label(src)} selected. Capture a key or enter its name.")

        def sync_key(self, *_):
            if self.capture_target and self.table.selection() != (self.capture_target,):
                self.cancel_key_capture()
            if self.table.selection():
                src = self.table.selection()[0]
                if self.live.pending and self.live.pending != src:
                    self.live.cancel_pending()
                self.key.set(self.mapping.get(src, "").removeprefix("KEY_"))
            self.update_readout()
            self.redraw()

        def listen(self):
            if not self.dev:
                self.status.set("Select a USB controller first.")
                return
            if self.listening:
                self.stop()
                self.status.set("Listening cancelled.")
                return
            self.stop()
            self.listening = True
            self.listen_btn.configure(text="Cancel listening")
            self.status.set("Press a controller button, D-pad direction, or move a stick.")

        def begin_key_capture(self, src):
            if not self.pad or not self.table.exists(src) or not self.can_edit():
                self.status.set("Focus PadBind and select a controller input first.")
                return
            self.capture_target = src
            self.live.pending = src
            self.lights = self.live.lit(time.monotonic())
            self.capture_btn.configure(text="Cancel capture")
            self.canvas.focus_set()
            self.update_readout()
            self.redraw()
            self.status.set(f"{self.pad.label(src)} selected. Press the keyboard key now. No Enter needed.")

        def toggle_key_capture(self):
            if self.capture_target:
                self.cancel_key_capture()
                self.live.cancel_pending()
                self.lights = self.live.lit(time.monotonic())
                self.update_readout()
                self.redraw()
                self.status.set("Keyboard capture cancelled. Existing binding unchanged.")
            elif self.table.selection():
                self.begin_key_capture(self.table.selection()[0])
            else:
                self.status.set("Select a controller input first.")

        def cancel_key_capture(self):
            self.capture_target = None
            self.capture_btn.configure(text="Capture key")

        def cancel_edit_session(self):
            self.cancel_key_capture()
            self.live.cancel_pending()
            self.learning_slot = None
            self.listening = False
            self.listen_btn.configure(text="Listen once")
            self.update_picture_note()

        def record_keyboard_press(self, event):
            src = self.capture_target
            if not src:
                return
            if not self.can_edit() or self.table.selection() != (src,) or not self.pad:
                self.cancel_key_capture()
                return "break"
            key = capture_key_name(event.keysym, event.keycode, self.x11_capture)
            if key:
                self.key.set(key.removeprefix("KEY_"))
                self.bind_key()
                self.status.set(f"Captured {event.keysym} (code {event.keycode}) → {key}. Save or switch to your game.")
            else:
                self.status.set(f"Received {event.keysym} (code {event.keycode}), but couldn't map it.")
            return "break"

        def bind_key(self):
            if not self.can_edit():
                self.status.set("Focus PadBind before editing.")
                return
            if not self.table.selection():
                self.status.set("Select or listen for an input first.")
                return
            try:
                key = key_name(self.key.get())
                src = self.table.selection()[0]
                self.cancel_key_capture()
                self.mapping[src] = key
                self.live.commit(src)
                self.lights = self.live.lit(time.monotonic())
                self.table.item(src, values=(self.pad.label(src), key.removeprefix("KEY_")))
                self.update_readout()
                self.redraw()
                self.status.set(f"{self.pad.label(src)} → {key.removeprefix('KEY_')}. Save or switch to your game.")
            except ValueError as ex:
                self.status.set(str(ex))

        def clear(self):
            if not self.can_edit():
                self.status.set("Focus PadBind before editing.")
                return
            if self.table.selection():
                self.cancel_key_capture()
                src = self.table.selection()[0]
                self.mapping.pop(src, None)
                self.live.commit(src)
                self.lights = self.live.lit(time.monotonic())
                self.table.item(src, values=(self.pad.label(src), ""))
                self.key.set("")
                self.update_readout()
                self.redraw()

        def toggle_sticks(self):
            if self.live.pending and not self.sticks.get() and is_stick(self.live.pending):
                self.live.cancel_pending()
            self.render()

        def cancel_selection(self):
            self.cancel_key_capture()
            self.learning_slot = None
            self.update_picture_note()
            self.live.cancel_pending()
            self.listening = False
            self.listen_btn.configure(text="Listen once")
            self.lights = self.live.lit(time.monotonic())
            if self.table.selection():
                self.table.selection_remove(*self.table.selection())
            self.key.set("")
            self.update_readout()
            self.redraw()
            self.status.set("Selection cleared. Press a control to keep testing.")

        def can_edit_profile(self):
            if not self.can_edit():
                self.status.set("Focus PadBind before editing.")
                return False
            if not self.pad:
                self.status.set("Select a USB controller first.")
                return False
            return True

        def replace_bindings(self, mapping, source):
            if self.mapping and self.mapping != mapping and not messagebox.askyesno(
                    "Replace current bindings?", f"Load {source} into the editor? Saved profile files will not change.",
                    parent=root):
                return
            self.mapping = mapping
            self.profile_feedback = ProfileFeedback("Loaded", source, mapping.copy())
            self.live.cancel_pending()
            self.render()
            self.status.set(f"Loaded {source}. The list is updated. Switch away to use these binds.")

        def load_starter(self):
            if not self.can_edit_profile():
                return
            name = self.preset.get()
            mapping = starter_mapping(self.pad, name)
            if mapping:
                self.replace_bindings(mapping, name)
            else:
                self.status.set("No compatible button or D-pad codes for this preset. Bind the controls manually.")

        def load_custom(self):
            if not self.can_edit_profile():
                return
            selected = filedialog.askopenfilename(parent=root, title="Load custom profile",
                initialdir=self.custom_dir if self.custom_dir.exists() else path.parent,
                filetypes=[("PadBind profiles", "*.json")])
            if selected:
                try:
                    data = read_profile(Path(selected))
                    if not same_model(self.pad.identity, data["device"]):
                        raise ValueError("This custom profile was saved for a different controller model.")
                    self.replace_bindings({k: v for k, v in data["mapping"].items() if k in self.pad.sources},
                                          Path(selected).stem)
                except (OSError, ValueError) as ex:
                    self.status.set(str(ex))

        def save_custom(self):
            if not self.pad:
                self.status.set("Select a USB controller first.")
                return
            # Save As keeps named profiles separate from the active quick-save.
            try:
                self.custom_dir.mkdir(parents=True, exist_ok=True)
                selected = filedialog.asksaveasfilename(parent=root, title="Save custom profile",
                    initialdir=self.custom_dir, defaultextension=".json",
                    filetypes=[("PadBind profiles", "*.json")])
                if selected:
                    selected = Path(selected)
                    target = custom_profile_path(selected.parent, selected.stem)
                    if selected != target:
                        raise ValueError("Choose a valid profile name ending in .json.")
                    save_profile(target, self.pad, self.mapping)
                    self.profile_feedback = ProfileFeedback("Saved preset", target.stem, self.mapping.copy())
                    self.update_readout()
                    self.status.set(f"Saved preset {target.stem}. You’re already using these binds; no reload needed.")
            except (OSError, ValueError) as ex:
                self.status.set(str(ex))

        def save(self):
            if not self.pad:
                self.status.set("Select a USB controller first.")
                return
            try:
                save_profile(path, self.pad, self.mapping)
                self.profile_feedback = ProfileFeedback("Saved", "default profile", self.mapping.copy())
                self.update_readout()
                self.status.set("Default profile saved. This is what PadBind opens next time.")
            except OSError as ex:
                self.status.set(str(ex))

        def toggle(self):
            self.output_error = ""
            if not self.auto_play.get():
                self.stop()
            self.update_readout()

        def update_focus(self, now):
            focused = self.window_focused()
            mode = focus_mode(focused, self.auto_play.get(), bool(self.mapping and self.pad))
            if mode != self.focus_state:
                # Never carry a half-finished double-tap or a held virtual key
                # across the edit/play boundary.
                if self.out:
                    self.out.release()
                if self.native and mode != "play":
                    self.native.release()
                self.cancel_edit_session()
                self.live.last_output = None
                self.focus_state = mode
                if self.out and mode == "play":
                    self.out.mapping = {src: KEYS[key] for src, key in self.mapping.items()}
            if mode == "play" and self.out is None and not self.output_error:
                try:
                    self.out = start_output(self.mapping, reusable=True)
                    if self.filter_native.get():
                        self.native = open_filter(self.dev, self.pad)
                    self.output_ready_at = now + OUTPUT_SETTLE_SECONDS
                    self.output_warming = True
                except (OSError, ValueError, UInputError) as ex:
                    if not os.path.exists("/dev/uinput"):
                        self.output_error = "Not running · /dev/uinput is missing"
                    elif getattr(ex, "errno", None) in (errno.EACCES, errno.EPERM) or not os.access("/dev/uinput", os.W_OK):
                        self.output_error = "Not running · no access to /dev/uinput"
                    else:
                        self.output_error = f"Not running · {ex}"
                    self.status.set("See the README for Linux permissions. No keystrokes are being sent.")
            if self.output_warming and now >= self.output_ready_at:
                self.output_warming = False
            if mode == "play" and self.native and not self.output_warming and not self.output_error:
                try:
                    self.native.acquire(self.mapping)
                except OSError as ex:
                    self.output_error = f"Not running · could not take control of the gamepad: {ex}"
                    self.status.set("Close any other remapper, then uncheck and recheck auto-run to retry.")

        def poll(self):
            now = time.monotonic()
            if not self.share_results.empty():
                self.status.set(self.share_results.get_nowait())
                self.sharing = False
            changed = False
            try:
                previous = self.focus_state, self.output_warming, self.output_error, self.sending()
                self.update_focus(now)
                changed = previous != (self.focus_state, self.output_warming, self.output_error, self.sending())
                if self.dev and (isinstance(self.dev, ControllerDevice) or select.select([self.dev.fd], [], [], 0)[0]):
                    for event in self.dev.read():
                        if self.native:
                            self.native.feed(event)
                        for src, down in self.state.feed(event):
                            if src and down:
                                self.observed.add(src)
                            sender = self.out if self.sending() else None
                            emitted = sender.apply([(src, down)]) if sender else ()
                            bindable = bool(src and self.table.exists(src))
                            editable = self.focus_state == "edit"
                            latched = self.live.feed(src, down, now, sender, emitted,
                                                     bindable=bindable and editable)
                            changed = True
                            if down and bindable and self.learning_slot:
                                slot, self.learning_slot = self.learning_slot, None
                                teach_picture_slot(self.pad, self.picture, slot, src)
                                self.live.cancel_pending()
                                self.update_picture_note()
                                self.select_input(src)
                                if self.persist_picture():
                                    self.status.set("Physical spot learned. Set a key to bind it.")
                            elif down and bindable and (self.listening or latched):
                                self.select_input(src, capture=latched)

            except BlockingIOError:
                pass
            except OSError as ex:
                self.close_dev()
                self.render()
                self.status.set(f"Controller or output lost: {ex}. Reconnect and click Refresh.")
            lights = self.live.lit(now)
            if lights != self.lights:
                self.lights = lights
                self.redraw()
            if changed:
                self.update_readout()
            root.after(15, self.poll)

    Window()
    root.mainloop()

def event_name(kind, code):
    names = (E.KEY if kind == E.EV_KEY else E.ABS).get(code, f"code {code}")
    return "/".join(names) if isinstance(names, (tuple, list)) else names


def inspect_controller(path=None):
    pads, denied = discover()
    if path:
        pads = [p for p in pads if p.path == path]
    if len(pads) != 1:
        raise ValueError("Pick one readable USB controller from --list and pass its event path to --inspect."
                         + (f" Permission denied for {denied} USB input node(s)." if denied else ""))
    pad = pads[0]
    dev = open_controller(pad)
    try:
        current = pad_info(dev)
        if not current or current.identity != pad.identity:
            raise ValueError("Controller changed; list devices again.")
        print(f"{pad.path}: {pad.name} ({pad.identity['vendor']:04x}:{pad.identity['product']:04x})")
        print(f"  {len(pad.members) or 1} input interface(s)")
        caps = {}
        for node in dev.devices if isinstance(dev, ControllerDevice) else (dev,):
            print(f"  Interface: {getattr(node, 'path', pad.path)} · {getattr(node, 'name', pad.name)}")
            for kind, codes in node.capabilities(absinfo=False).items():
                caps.setdefault(kind, set()).update(codes)
        for kind, title in ((E.EV_KEY, "Button"), (E.EV_ABS, "Axis")):
            for code in sorted(caps.get(kind, ())):
                print(f"  {title} {code:3d}: {event_name(kind, code)}")
        print("Press controls one at a time. Compare codes, not button names. Ctrl+C stops. No output is sent.", flush=True)
        for event in dev.read_loop():
            if event.type in (E.EV_KEY, E.EV_ABS):
                kind = "Button" if event.type == E.EV_KEY else "Axis"
                print(f"Interface {getattr(event, 'interface_index', 0)} · {kind} {event.code:3d} {event_name(event.type, event.code)} = {event.value}", flush=True)
    except KeyboardInterrupt:
        return
    finally:
        dev.close()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", action="version", version=f"PadBind {VERSION}")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="list readable USB gamepads and bindable inputs")
    mode.add_argument("--inspect", nargs="?", const="", metavar="EVENT_PATH",
                      help="show actual button/axis events from a selected USB gamepad, no output")
    mode.add_argument("--import-controller", type=Path, metavar="JSON", help="validate and import a community layout into the repository database")
    mode.add_argument("--submit-controller", type=Path, metavar="JSON", help="upload an exported controller layout using gh auth")
    mode.add_argument("--run", action="store_true", help="run a saved profile without the GUI")
    cli.add_argument("--allow-native", action="store_true", help="with --run, also pass mapped controls through as native gamepad input")
    cli.add_argument("--trace", action="store_true", help="with --run, show controller presses and keyboard writes")
    cli.add_argument("--profile", type=Path, default=PROFILE, help="path to a profile JSON file")
    args = cli.parse_args()
    if (args.trace or args.allow_native) and not args.run:
        cli.error("--trace and --allow-native require --run")
    try:
        if args.import_controller:
            print(import_record(args.import_controller))
        elif args.submit_controller:
            print(submit_controller(args.submit_controller))
        elif args.list:
            pads, denied = discover()
            for pad in pads:
                print(f"{pad.path}: {pad.name} ({pad.identity['vendor']:04x}:{pad.identity['product']:04x})")
                guess = detect_picture(pad)
                report = controller_report(pad)
                print(f"  {len(report['buttons'])} buttons, {len(report['axes'])} axes · First guess: {guess.mode} ({guess.reason})")
                for src in pad.sources:
                    print(f"  {src:12s} {pad.label(src)}")
            if not pads:
                print("No readable USB gamepads." + (f" {denied} USB input node(s) denied access." if denied else ""))
                return 1
        elif args.inspect is not None:
            inspect_controller(args.inspect or None)
        elif args.run:
            run_profile(args.profile, trace=args.trace, allow_native=args.allow_native)
        else:
            gui(args.profile)
    except (OSError, ValueError, RuntimeError, UInputError) as ex:
        print(f"PadBind: {ex}", file=sys.stderr)
        return 1
    except ImportError as ex:
        print(f"PadBind: {ex}. Install python3-tk.", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
