# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27"]
# ///
"""Run BeHive on one question: run_behive.py request.json result.json

Talks to a BeHive server you have already started, by default at http://127.0.0.1:8091.
Its command-line mode without a database is a cut-down version that writes no report, so it
would not be a fair comparison. The server chooses the model: start it with BEHIVE_MODEL set
to the model being tested, and set the same BEHIVE_MODEL here so the adapter can check it.

BeHive can't cancel a question. When time runs out, the adapter runs BEHIVE_STOP_COMMAND if it is
set. Without it, the old question keeps running and slows down the next one.
"""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import httpx

request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
configured = os.environ.get("BEHIVE_MODEL", "")
if configured not in (request["model"], f"openai/{request['model']}"):
    sys.exit(f"BEHIVE_MODEL is {configured!r}, but this test uses {request['model']!r}")

key = os.environ.get("BEHIVE_API_KEY")
client = httpx.Client(
    base_url=os.environ.get("BEHIVE_API_URL", "http://127.0.0.1:8091"),
    headers={"X-API-Key": key} if key else {},
    timeout=60,
    trust_env=False,
)


def get(path: str) -> dict:
    response = client.get(path)
    if response.status_code == 409:  # finished without a report
        sys.exit(f"BeHive: {response.json().get('reason')}")
    response.raise_for_status()
    return response.json()


depth = int(os.environ.get("BEHIVE_DEPTH", "3"))
started = client.post("/research", json={"topic": request["question"], "depth": depth})
started.raise_for_status()
mission = started.json()["job_id"]
deadline = time.monotonic() + request["max_seconds"]
while get(f"/research/{mission}/status")["status"] not in ("done", "empty", "error", "cancelled"):
    if time.monotonic() > deadline:
        subprocess.run(shlex.split(os.environ.get("BEHIVE_STOP_COMMAND", "true")), check=True)
        sys.exit(f"BeHive was stopped after {request['max_seconds']:g} seconds")
    time.sleep(5)
report = get(f"/research/{mission}/report")
if not report["report_available"]:
    sys.exit(f"BeHive: {report['reason']}")
Path(sys.argv[2]).write_text(json.dumps({"report": report["synthesis"]}), encoding="utf-8")
