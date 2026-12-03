"""Portable, privacy-limited controller catalog validation (no evdev needed)."""
import hashlib
import json
from pathlib import Path
import re

CATALOG = Path(__file__).resolve().parent / "controller-db"
REPOSITORY = "mayfairefinds-debug/PadBind"
LAYOUTS = {"Detected", "Xbox", "Xbox Pro", "PlayStation", "Switch Pro V", "Custom"}


def signature(report):
    return hashlib.sha256(json.dumps(report, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def validate_report(report, nested=False):
    expected = {"name", "vendor", "product", "buttons", "axes"}
    if not isinstance(report, dict) or set(report) not in (expected, expected | {"interfaces"}):
        raise ValueError("Invalid controller report fields.")
    if not isinstance(report["name"], str) or not 1 <= len(report["name"]) <= 256:
        raise ValueError("Invalid controller name.")
    if any(type(report[k]) is not int or not 0 <= report[k] <= 65535 for k in ("vendor", "product")):
        raise ValueError("Invalid USB IDs.")
    buttons = report["buttons"]
    axes = report["axes"]
    if (not isinstance(buttons, list) or len(buttons) > 4096
            or any(type(c) is not int or not 0 < c <= 0x2ff for c in buttons)
            or buttons != sorted(buttons)):
        raise ValueError("Invalid button codes.")
    if not isinstance(axes, list) or len(axes) > 64:
        raise ValueError("Invalid axes.")
    result = {f"1:{c}:0" for c in buttons}
    codes = set()
    for axis in axes:
        if (not isinstance(axis, dict) or set(axis) != {"code", "min", "max"}
                or any(type(axis[k]) is not int for k in axis)
                or not 0 <= axis["code"] <= 0x3f or axis["code"] in codes
                or not -(2**31) <= axis["min"] < axis["max"] < 2**31):
            raise ValueError("Invalid axis range.")
        code = axis["code"]
        codes.add(code)
        # Match PadBind's directional controls, including one-sided triggers.
        directions = (1,) if code in {2, 5, 6, 9, 10} and axis["min"] >= 0 else (-1, 1)
        result.update(f"3:{code}:{d}" for d in directions)
    if "interfaces" in report:
        interfaces = report["interfaces"]
        if nested or not isinstance(interfaces, list) or not 2 <= len(interfaces) <= 32:
            raise ValueError("Invalid interfaces.")
        result, ids = set(), set()
        for index, member in enumerate(interfaces):
            if (not isinstance(member, dict) or set(member) != {"id", "primary", "report"}
                    or not isinstance(member["id"], str) or not re.fullmatch("[0-9a-f]{12}", member["id"])
                    or member["id"] in ids or member["primary"] is not (index == 0)):
                raise ValueError("Invalid interface descriptor.")
            ids.add(member["id"])
            sources = validate_report(member["report"], nested=True)
            result.update(f"{s}:{member['id']}" if index else s for s in sources)
    return result


def validate_record(row):
    allowed = {"version", "signature", "device", "confirmed_layout", "custom_base",
               "positions", "teaching", "observed_sources"}
    if not isinstance(row, dict) or set(row) != allowed or type(row["version"]) is not int or row["version"] != 1:
        raise ValueError("Invalid catalog record fields.")
    sources = validate_report(row["device"])
    if row["signature"] != signature(row["device"]):
        raise ValueError("Controller signature does not match report.")
    if row["confirmed_layout"] not in LAYOUTS or row["custom_base"] not in LAYOUTS - {"Custom"}:
        raise ValueError("Invalid picture selection.")
    if not isinstance(row["observed_sources"], list) or not row["observed_sources"] or any(s not in sources for s in row["observed_sources"]):
        raise ValueError("Test at least one input before sharing a layout.")
    if not isinstance(row["positions"], dict) or not isinstance(row["teaching"], dict):
        raise ValueError("Invalid layout data.")
    for src, xy in row["positions"].items():
        if (src not in sources or not isinstance(xy, list) or len(xy) != 2
                or any(type(v) not in (int, float) or not 0 <= v <= 10000 for v in xy)):
            raise ValueError("Invalid control position.")
    for slot, src in row["teaching"].items():
        if (not isinstance(slot, str) or len(slot) > 80 or src not in sources
                or ":" not in slot or slot.split(":")[0] not in LAYOUTS):
            raise ValueError("Invalid learned control.")
    return row


def load_catalog(directory=CATALOG):
    records = {}
    for path in sorted(directory.glob("*.json")):
        try:
            row = validate_record(json.loads(path.read_text(encoding="utf-8")))
            records[row["signature"]] = row
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return records


def import_record(source, directory=CATALOG):
    row = validate_record(json.loads(Path(source).read_text(encoding="utf-8")))
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (row["signature"] + ".json")
    target.write_text(json.dumps(row, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return target
