"""Local dispatcher: job queue, worker registry, leases/heartbeats, run pipelines, HTTP API + web UI.

Run:  py -m frankenstein.dispatcher            (binds 0.0.0.0:8700 by default)
Pure standard library. One process; the coordinator is called from here.

The code lives in one module per part (see Hub below); this file joins them and starts the server.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import threading
import time

from . import storage
from .common import load_config, now
from .providers import make_provider
from .httpapi import QuietServer, make_handler
from .jobqueue import DEFAULT_OVERFLOW, JobQueueMixin
from .runstore import RunStoreMixin
from .pipeline_event import EventPipelineMixin
from .pipeline_chat import ChatPipelineMixin


class Hub(JobQueueMixin, RunStoreMixin, EventPipelineMixin, ChatPipelineMixin):
    """The dispatcher's shared state (workers, jobs, runs, chats, events) and its parts, one module each:
    jobqueue.py (queue + leases), runstore.py (run records + views), pipeline_event.py (event brief),
    pipeline_chat.py (chat mode + chats). The web server is httpapi.py."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.workers: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.batches: dict[str, list[str]] = {}
        self.events = collections.deque(maxlen=800)
        self.seq = 0
        self.provider = make_provider(cfg)
        ov = cfg.get("dispatcher", {}).get("overflow")
        self.overflow: dict[str, list[str]] = DEFAULT_OVERFLOW if ov is None else ov
        # finished runs (earlier sessions + ones moved out of memory): only a small index lives in memory; the full
        # view is read from runs/<id>/run.json when someone opens it (a few recent ones cached)
        self.archived: dict[str, dict] = {}  # id -> {id, status, question, submitted}
        self._archive_cache: collections.OrderedDict = collections.OrderedDict()
        if os.path.isdir(storage.RUNS_DIR):
            for rid in os.listdir(storage.RUNS_DIR):
                p = os.path.join(storage.RUNS_DIR, rid, "run.json")
                if os.path.exists(p):
                    try:
                        with open(p, encoding="utf-8") as f:
                            self._index_archived(json.load(f))
                    except (OSError, ValueError, KeyError):
                        pass
        self.chats: dict[str, dict] = {}  # conversations: {id, title, created, updated, runs: [run ids]}
        if os.path.isdir(storage.CHATS_DIR):
            for fn in os.listdir(storage.CHATS_DIR):
                try:
                    with open(os.path.join(storage.CHATS_DIR, fn), encoding="utf-8") as f:
                        c = json.load(f)
                    self.chats[c["id"]] = c
                except (OSError, ValueError, KeyError):
                    pass
        threading.Thread(target=self._reaper, daemon=True).start()

    # ------------------------------------------------------------ events
    def event(self, kind: str, msg: str, **kw):
        with self.lock:
            self.seq += 1
            ev = {"seq": self.seq, "t": now(), "type": kind, "msg": msg, **kw}
            self.events.append(ev)
            run = self.runs.get(kw.get("run_id") or "")
            if run is not None:
                run["events"].append(ev)
        print(f"[{time.strftime('%H:%M:%S')}] {kind:<14} {msg}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="Frankenstein dispatcher + job board")
    ap.add_argument("--host"); ap.add_argument("--port", type=int); ap.add_argument("--config")
    args = ap.parse_args()
    cfg = load_config(args.config)
    host = args.host or cfg["dispatcher"]["host"]
    port = args.port or cfg["dispatcher"]["port"]
    os.makedirs(storage.RUNS_DIR, exist_ok=True)
    hub = Hub(cfg)
    from .devices import load_devices, start_executors
    dcfg = load_devices()
    if dcfg:
        hub.devices_cfg = dcfg
        start_executors(hub, dcfg)
    srv = QuietServer((host, port), make_handler(hub))
    srv.daemon_threads = True
    print(f"Frankenstein dispatcher on http://{host}:{port}  coordinator={hub.provider.label()}  models={cfg['models']}")
    srv.serve_forever()


# Names other code imports from frankenstein.dispatcher (kept so nothing else has to change). To point the data
# folders somewhere else (tests), set them on frankenstein.storage, which every module reads at call time.
from .httpapi import MAX_BODY  # noqa: E402,F401
from .jobqueue import TERMINAL  # noqa: E402,F401
from .runstore import STATE_RUNS, _job_view, overlap_stats  # noqa: E402,F401
from .storage import CHATS_DIR, PACKETS_DIR, RUNS_DIR, UI_DIR, atomic_write_json  # noqa: E402,F401


if __name__ == "__main__":
    main()
