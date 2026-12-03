"""Read untrusted issue data as JSON and produce one validated catalog file."""
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller_catalog import import_record, validate_record


def extract_record(event):
    issue = event["issue"]
    if not re.fullmatch(r"Controller layout: [0-9a-f]{64}", issue["title"]):
        raise ValueError("Not a controller submission.")
    body = issue.get("body") or ""
    if len(body) > 60000:
        raise ValueError("Submission too large.")
    match = re.search(r"```json\s*\n(.*?)\n```", body, re.S)
    if not match:
        raise ValueError("Missing controller JSON.")
    row = validate_record(json.loads(match[1]))
    if issue["title"] != "Controller layout: " + row["signature"]:
        raise ValueError("Issue title does not match controller signature.")
    return row


if __name__ == "__main__":
    row = extract_record(json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()))
    source = Path(os.environ["RUNNER_TEMP"]) / "controller.json"
    source.write_text(json.dumps(row), encoding="utf-8")
    print(import_record(source))
