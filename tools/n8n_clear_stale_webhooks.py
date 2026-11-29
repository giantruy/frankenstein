"""Remove n8n webhook registrations left behind by workflows that are no longer active.

  py tools/n8n_clear_stale_webhooks.py [--db %USERPROFILE%\\.n8n\\database.sqlite] [--dry-run]

Why: `n8n unpublish:workflow` run while n8n is stopped marks the workflow inactive but can leave its rows in
webhook_entity. Those rows still claim the webhook paths, so another workflow with the same paths (the combined
"Frankenstein" workflow replacing the old split ones) fails to activate with "The URL path ... is already taken".
Only rows whose workflow is inactive (or gone) are removed; n8n recreates rows for active workflows on start.
Run it with n8n stopped. A copy of the database is written next to it first (database.sqlite.bak-<time>).
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(os.path.expanduser("~"), ".n8n", "database.sqlite"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not os.path.exists(a.db):
        raise SystemExit(f"n8n database not found: {a.db}")
    con = sqlite3.connect(a.db)
    cols = {r[1] for r in con.execute("pragma table_info(workflow_entity)")}
    active = "w.activeVersionId IS NOT NULL" if "activeVersionId" in cols else "w.active = 1"
    stale = con.execute(f"SELECT h.workflowId, h.webhookPath, h.method FROM webhook_entity h "
                        f"LEFT JOIN workflow_entity w ON w.id = h.workflowId WHERE w.id IS NULL OR NOT ({active})").fetchall()
    if not stale:
        print("no stale webhook registrations")
        return
    for wf, path, method in stale:
        print(f"stale: {method} /webhook/{path}  (workflow {wf})")
    if a.dry_run:
        return
    con.close()
    bak = f"{a.db}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(a.db, bak)
    print(f"backup: {bak}")
    con = sqlite3.connect(a.db)
    with con:
        for wf, path, method in stale:
            con.execute("DELETE FROM webhook_entity WHERE workflowId = ? AND webhookPath = ? AND method = ?", (wf, path, method))
    print(f"removed {len(stale)} stale registration(s)")


if __name__ == "__main__":
    main()
