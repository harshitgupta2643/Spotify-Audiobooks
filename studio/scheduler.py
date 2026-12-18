"""Continuous daily scheduler daemon that runs until paused or stopped manually."""

from __future__ import annotations

import signal
import time
from datetime import datetime

from studio.config import StudioConfig
from studio.db import StudioDB
from studio.pipeline import run_daily_cycle
from studio.weekly_review import current_week_key, generate_weekly_review


def _parse_hhmm(value: str, default: tuple[int, int] = (8, 0)) -> tuple[int, int]:
    try:
        parts = value.strip().split(":")
        return int(parts[0]), int(parts[1])
    except Exception:
        return default


def run_daemon(cfg: StudioConfig, db: StudioDB) -> None:
    """Block and run daily episodes & weekly digests automatically until stopped."""
    stop_signal = {"flag": False}

    def _handle_stop(signum: int, _frame: object) -> None:
        print(f"[scheduler] Received signal {signum}, exiting cleanly...")
        stop_signal["flag"] = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    daily_h, daily_m = _parse_hhmm(str(cfg.schedule.get("daily_time", "08:00")), (8, 0))
    review_day = int(cfg.schedule.get("weekly_review_day", 6))  # 0=Mon .. 6=Sun
    review_h, review_m = _parse_hhmm(str(cfg.schedule.get("weekly_review_time", "20:00")), (20, 0))
    poll_sec = max(5, int(cfg.schedule.get("poll_interval_seconds", 30)))

    print(
        f"[scheduler] Started continuously | daily_time={daily_h:02d}:{daily_m:02d} | "
        f"weekly_review=day {review_day} @ {review_h:02d}:{review_m:02d} | poll={poll_sec}s"
    )
    print(f"[scheduler] Automation status: {db.get_automation_status()} (stop anytime with `python -m studio stop`)")

    last_review_week = db.get_control("last_weekly_review_key", "")

    while not stop_signal["flag"]:
        status = db.get_automation_status()
        now = datetime.now()

        if status == "stopped":
            print("[scheduler] Control status is 'stopped'. Exiting daemon cleanly.")
            break

        if status == "running":
            today_str = now.date().isoformat()
            # Trigger daily episode if current time >= scheduled daily time and not yet published today
            if (now.hour, now.minute) >= (daily_h, daily_m) and not db.has_episode_for_date(today_str):
                try:
                    result = run_daily_cycle(cfg, db, publish_date=today_str, run_type="daily")
                    print(f"[scheduler] {result['message']}")
                except Exception as exc:
                    print(f"[scheduler] ERROR in daily cycle: {exc}")

            # Trigger weekly review digest on the scheduled weekday & time
            wk = current_week_key(now)
            if (
                now.weekday() == review_day
                and (now.hour, now.minute) >= (review_h, review_m)
                and last_review_week != wk
            ):
                try:
                    res = generate_weekly_review(cfg, db, notify=True)
                    last_review_week = wk
                    db.set_control("last_weekly_review_key", wk)
                    print(f"[scheduler] Weekly review generated: {res['markdown_path']}")
                except Exception as exc:
                    print(f"[scheduler] ERROR generating weekly review: {exc}")

        time.sleep(poll_sec)
