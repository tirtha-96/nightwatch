"""Replay a Night file (like Night_Watch_Night_0.json) against the running service and diff answers.

Usage:  python replay.py Night_Watch_Night_0.json [http://localhost:8000]
Out-of-order waves are sent concurrently in the wave's order (staggered 50 ms).
Each run uses a fresh session_id so you can replay many times.
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid


def post(base, ev):
    req = urllib.request.Request(base + "/decide", data=json.dumps(ev).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def compare(exp_status, exp, got_status, got):
    diffs = []
    if exp_status != got_status:
        diffs.append(f"status {got_status} != {exp_status}")
    for k in GRADED:
        if k == "facts":
            for fk, fv in (exp.get("facts") or {}).items():
                if (got.get("facts") or {}).get(fk, "<absent>") != fv:
                    diffs.append(f"facts.{fk}: {got.get('facts', {}).get(fk, '<absent>')} != {fv}")
        elif k in exp and exp.get(k) != got.get(k):
            diffs.append(f"{k}: {got.get(k)} != {exp.get(k)}")
    return diffs


def main():
    night = json.load(open(sys.argv[1], encoding="utf-8"))
    base = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8000"
    sid = "T-" + uuid.uuid4().hex[:8]
    dels = night["deliveries"]
    results = {}
    i, ok, bad = 0, 0, 0
    while i < len(dels):
        d = dels[i]
        if d["wave"] == "seq":
            group = [d]
            i += 1
        else:
            j = i
            while j < len(dels) and dels[j]["wave"] == d["wave"] and dels[j].get("block") == d.get("block"):
                j += 1
            group = dels[i:j]
            i = j
        if len(group) == 1:
            ev = dict(group[0]["event"], session_id=sid)
            results[id(group[0])] = post(base, ev)
        else:
            # send in the wave's declared order
            order = next((w["order"] for w in night["waves"] if w["kind"] == d["wave"]), None)
            if order:
                group = sorted(group, key=lambda g: order.index(g["event"]["seq"]) if g["event"]["seq"] in order else 99)
            ths = []
            for g in group:
                def run(g=g):
                    results[id(g)] = post(base, dict(g["event"], session_id=sid))
                t = threading.Thread(target=run)
                t.start()
                ths.append(t)
                time.sleep(0.05)
            for t in ths:
                t.join()
        for g in group:
            st, body = results[id(g)]
            diffs = compare(g["status"], g["body"], st, body)
            seq = g["event"].get("seq")
            if diffs:
                bad += 1
                print(f"FAIL seq {seq} {g['event'].get('type')}: " + "; ".join(diffs))
            else:
                ok += 1
                print(f"ok   seq {seq} {g['event'].get('type')}: {json.dumps(body, ensure_ascii=False)[:140]}")
    print(f"\n{ok} ok, {bad} failed")


if __name__ == "__main__":
    main()
