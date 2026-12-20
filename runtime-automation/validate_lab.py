#!/usr/bin/env python3
"""Red/green validator for the evidence-gate showroom lab.

Exit 0 + {"state": "green"} when the lab environment is complete:
gate deployed, claims preregistered at startup, preregistration
enforced, criteria immutable, falsification sticky, and quarantine
binding evidence to its producer. Any failure is state red with a
reason.

Run from the terminal tab: python3 runtime-automation/validate_lab.py
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

NAMESPACE = os.environ.get("PROJECT_NAME", "evidence-gate")
GATE = f"http://evidence-gate.{NAMESPACE}.svc:8080"


def oc(*args):
    result = subprocess.run(["oc", *args], capture_output=True, text=True)
    return result.returncode == 0, (result.stdout or result.stderr).strip()


def post(path, payload):
    request = urllib.request.Request(
        f"{GATE}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read())
        except Exception:  # noqa: BLE001 - body may not be JSON
            body = {}
        return error.code, body


def get(path):
    try:
        with urllib.request.urlopen(f"{GATE}{path}", timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read())
        except Exception:  # noqa: BLE001
            body = {}
        return error.code, body


def main():
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    ok, out = oc("-n", NAMESPACE, "rollout", "status", "deploy/evidence-gate")
    check("gate-deployed", ok and "successfully" in out, out[:120])

    # preregistration: both config claims registered at startup
    status, claims = get("/api/v1/claims")
    registered = {
        claim.get("claim_id"): claim
        for claim in claims.get("claims", claims if isinstance(claims, list) else [])
    } if status == 200 else {}
    check(
        "claims-preregistered",
        "accuracy-at-least-90" in registered
        and "latency-p95-under-500ms" in registered,
        f"http={status} claims={sorted(registered)}",
    )

    # rule 1: no measurement without preregistration -> 404
    status, body = post("/api/v1/measurements", {
        "claim_id": "never-registered-claim",
        "value": 42,
        "producer": "eval-harness-v1",
        "source_hash": "validator-run-0001",
    })
    check("unregistered-rejected", status == 404, f"http={status}")

    # rule 2: criteria are immutable -> 409 on re-registration
    status, body = post("/api/v1/register", {
        "claim_id": "accuracy-at-least-90",
        "threshold": 70,
        "direction": "at_least",
        "producer": "eval-harness-v1",
    })
    check("re-registration-refused", status == 409, f"http={status}")

    # rule 2b: a passing measurement echoes the registered threshold
    status, body = post("/api/v1/measurements", {
        "claim_id": "accuracy-at-least-90",
        "value": 93,
        "producer": "eval-harness-v1",
        "source_hash": "validator-run-0002",
    })
    check(
        "threshold-echoed",
        status == 200 and body.get("registered_threshold") == 90.0,
        f"http={status} body={body}",
    )

    # rule 3: falsification is sticky
    status, body = post("/api/v1/measurements", {
        "claim_id": "accuracy-at-least-90",
        "value": 61,
        "producer": "eval-harness-v1",
        "source_hash": "validator-run-0003",
    })
    check(
        "failure-falsifies",
        status == 200 and str(body.get("verdict", body.get("status", ""))).upper() == "FALSIFIED",
        f"http={status} body={body}",
    )
    post("/api/v1/measurements", {
        "claim_id": "accuracy-at-least-90",
        "value": 99,
        "producer": "eval-harness-v1",
        "source_hash": "validator-run-0004",
    })
    status, claim = get("/api/v1/claims/accuracy-at-least-90")
    state = str(claim.get("state", claim.get("status", ""))).upper()
    check(
        "falsification-sticky",
        status == 200 and state == "FALSIFIED",
        f"http={status} state={state}",
    )

    # rule 4: evidence is bound to its producer
    status, _ = post("/api/v1/measurements", {
        "claim_id": "accuracy-at-least-90",
        "value": 95,
        "producer": "impostor-harness",
        "source_hash": "validator-run-0005",
    })
    check("wrong-producer-quarantined", status == 403, f"http={status}")

    status, _ = post("/api/v1/measurements", {
        "claim_id": "accuracy-at-least-90",
        "value": 95,
        "producer": "eval-harness-v1",
        "source_hash": "short",
    })
    check("short-hash-quarantined", status == 403, f"http={status}")

    # the journal records decisions with the bar applied
    status, journal = get("/api/v1/journal")
    entries = journal.get("entries", journal if isinstance(journal, list) else [])
    check(
        "journal-records-decisions",
        status == 200 and len(entries) > 0,
        f"http={status} entries={len(entries)}",
    )

    state = "green" if all(c["ok"] for c in checks) else "red"
    print(json.dumps({"state": state, "checks": checks}, indent=2))
    sys.exit(0 if state == "green" else 1)


if __name__ == "__main__":
    main()
