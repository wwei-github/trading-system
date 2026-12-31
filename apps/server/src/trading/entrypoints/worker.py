"""后台任务入口：循环认领并执行回测任务。

用法：python -m trading.entrypoints.worker --once  或  python -m trading.entrypoints.worker
"""
from __future__ import annotations

import argparse
import os
import time

from ..db import session_scope
from ..services.backtest import requeue_expired_jobs, run_pending_jobs
from ..services.paper import record_heartbeat


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="执行一轮后退出")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--max-jobs", type=int, default=10)
    args = parser.parse_args()
    worker_id = f"worker-{os.getpid()}"
    while True:
        with session_scope() as db:
            requeue_expired_jobs(db)
            processed = run_pending_jobs(db, max_jobs=args.max_jobs, worker_id=worker_id)
            record_heartbeat(db, service=worker_id, backlog=processed, detail={"processed": processed})
        if args.once:
            return
        if processed == 0:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
