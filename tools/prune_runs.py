"""Free disk space: delete old run folders under runs/ (their uploads, images and run.json).

  py tools/prune_runs.py --older-than-days 30            show what would go (nothing is deleted)
  py tools/prune_runs.py --older-than-days 30 --delete   delete it
  py tools/prune_runs.py --older-than-days 30 --delete --include-chats   also runs that belong to saved chats

Safe by default: a dry run unless --delete; runs still in a chat are kept (deleting them would empty those chat turns);
folders starting with "_" (chats, sessions, smoke tests) are never touched; anything newer than the cut-off stays.
Stop the dispatcher first, or restart it after deleting, so its run picker forgets the removed runs.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS = os.path.join(ROOT, "runs")


def folder_size(p: str) -> int:
    return sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(p) for f in fs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--older-than-days", type=float, required=True)
    ap.add_argument("--delete", action="store_true", help="really delete (default: only list)")
    ap.add_argument("--include-chats", action="store_true", help="also delete runs that belong to saved chats")
    a = ap.parse_args()
    if a.older_than_days < 1:
        sys.exit("--older-than-days must be at least 1")
    in_chats = set()
    cdir = os.path.join(RUNS, "_chats")
    if os.path.isdir(cdir):
        for fn in os.listdir(cdir):
            try:
                in_chats.update(json.load(open(os.path.join(cdir, fn), encoding="utf-8")).get("runs", []))
            except (OSError, ValueError):
                pass
    cutoff = time.time() - a.older_than_days * 86400
    picked, kept_chat, total = [], 0, 0
    for name in sorted(os.listdir(RUNS)) if os.path.isdir(RUNS) else []:
        p = os.path.join(RUNS, name)
        if name.startswith("_") or not os.path.isdir(p) or os.path.getmtime(p) > cutoff:
            continue
        if name in in_chats and not a.include_chats:
            kept_chat += 1
            continue
        size = folder_size(p)
        picked.append((name, size))
        total += size
    for name, size in picked:
        print(f"{'delete' if a.delete else 'would delete'}  {name}  ({size / 2**20:.1f} MB)")
        if a.delete:
            shutil.rmtree(os.path.join(RUNS, name), ignore_errors=True)
    print(f"{len(picked)} run(s), {total / 2**20:.1f} MB {'deleted' if a.delete else 'would be freed (add --delete)'}"
          + (f"; kept {kept_chat} that belong to chats (--include-chats to remove them too)" if kept_chat else ""))


if __name__ == "__main__":
    main()
