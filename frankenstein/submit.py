"""Submit a packet from the command line and wait for the reviewed answer.

  py -m frankenstein.submit --packet demo
  py -m frankenstein.submit --files a.txt b.pdf c.png --question "..."
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import time
import urllib.request

QUESTION = ("Create an event schedule that accounts for the venue rules and volunteer availability. "
            "Flag anything we still need to decide.")
CLUB_QUESTION = ("Create an event brief for the Spring Star Party that accounts for the venue rules, budget and volunteer "
                 "availability. Flag anything we still need to decide.")
QUESTIONS = {"club": CLUB_QUESTION}  # the benchmark asks the same question in every leg


def post(url, body):
    from .common import dispatcher_headers
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=dispatcher_headers())
    return json.load(urllib.request.urlopen(req, timeout=60))


def get(url):
    from .common import dispatcher_headers
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=dispatcher_headers()), timeout=60))


def submit(base, packet=None, files=None, question=QUESTION, options=None):
    body = {"question": question, "options": options or {}}
    if packet:
        body["packet"] = packet
    if files:
        body["files"] = [{"name": os.path.basename(f), "data_b64": base64.b64encode(open(f, "rb").read()).decode()}
                         for f in files]
    return post(base + "/api/runs", body)["run_id"]


def wait(base, run_id, quiet=False, poll=1.0):
    last = None
    while True:
        st = get(f"{base}/api/state?run={run_id}")["run"]
        if not quiet and st["status"] != last:
            print(time.strftime("%H:%M:%S"), "status:", st["status"], flush=True)
            last = st["status"]
        if st["status"] in ("done", "error"):
            return st
        time.sleep(poll)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dispatcher", default="http://127.0.0.1:8700")
    ap.add_argument("--packet")
    ap.add_argument("--files", nargs="*")
    ap.add_argument("--question", default=QUESTION)
    a = ap.parse_args()
    rid = submit(a.dispatcher, a.packet, a.files, a.question)
    print("run", rid, f"-> {a.dispatcher}/?run={rid}")
    st = wait(a.dispatcher, rid)
    if st.get("error"):
        print("ERROR", st["error"])
        return
    fin = st["final"] or {}
    print("\nSUMMARY:", fin.get("summary"))
    for s in fin.get("schedule", []):
        print(f"  {s['start']}-{s.get('end') or '':5} {s['activity']}  [{', '.join(s['citations'])}]")
    for c in fin.get("conflicts", []):
        print("CONFLICT:", c["topic"], "|", " vs ".join(f"{sd['claim']} [{', '.join(sd['citations'])}]" for sd in c["sides"]))
    for q in fin.get("questions", []):
        print("QUESTION:", q["question"], f"[{', '.join(q['citations'])}]")
    print("validation warnings:", st.get("final_errors"))
    print("overlap:", st.get("overlap"))


if __name__ == "__main__":
    main()
