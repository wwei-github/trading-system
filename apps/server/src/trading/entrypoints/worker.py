"""后台任务入口：循环认领并执行回测任务。

用法：python -m trading.entrypoints.worker --once  或  python -m trading.entrypoints.worker
"""
from __future__ import annotations

import argparse
import time

from ..db import session_scope
from ..services.backtest import requeue_expired_jobs, run_pending_jobs


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="执行一轮后退出")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--max-jobs", type=int, default=10)
    args = parser.parse_args()
    while True:
        with session_scope() as db:
            requeue_expired_jobs(db)
            processed = run_pending_jobs(db, max_jobs=args.max_jobs)
        if args.once:
            return
        if processed == 0:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
