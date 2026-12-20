import pathlib
import sys
import time

import requests

tmp = pathlib.Path(__file__).resolve().parent.parent / "data" / "jobs" / "_smoke.txt"
tmp.parent.mkdir(parents=True, exist_ok=True)
tmp.write_text("hello parser smoke\n第二行中文", encoding="utf-8")
with tmp.open("rb") as f:
    r = requests.post(
        "http://127.0.0.1:8300/v1/parse/jobs",
        files={"file": ("smoke.txt", f, "text/plain")},
        data={"filename": "smoke.txt"},
        timeout=30,
    )
print("submit", r.status_code, r.text)
r.raise_for_status()
job_id = r.json()["job_id"]
for _ in range(30):
    j = requests.get(f"http://127.0.0.1:8300/v1/parse/jobs/{job_id}", timeout=10).json()
    print("status", j.get("status"), j.get("error_message"))
    if j.get("status") in {"succeeded", "failed"}:
        print("docs", j.get("documents"))
        break
    time.sleep(1)
else:
    raise SystemExit("timeout")
if j.get("status") != "succeeded":
    raise SystemExit(2)
print("OK")
