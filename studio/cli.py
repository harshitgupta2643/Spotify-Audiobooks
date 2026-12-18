"""Command-line interface for Spotify Automated Audiobook & Daily Story Studio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from studio.audiobook_bundler import bundle_story_as_audiobook
from studio.config import load_config
from studio.dashboard import serve_dashboard
from studio.db import StudioDB
from studio.pipeline import run_daily_cycle
from studio.rss import build_rss_feed, validate_rss_feed
from studio.scheduler import run_daemon
from studio.spotify_client import SpotifyClient
from studio.weekly_review import generate_weekly_review


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="studio",
        description="Automated Spotify audiobook & daily 7-episode serialized story studio",
    )
    parser.add_argument("--config", default=None, help="Path to config.toml (optional)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize directories, database, and initial RSS feed")

    run_p = sub.add_parser("run-once", help="Generate and publish the next episode right now")
    run_p.add_argument("--force", action="store_true", help="Ignore pause/stop flag and daily limit")
    run_p.add_argument("--taste", default=None, help="Preferred taste_id if starting a brand-new story")
    run_p.add_argument("--lang", choices=["en", "hi"], default=None, help="Run only one language (default: config mode)")
    run_p.add_argument("--date", default=None, help="Override publish date (YYYY-MM-DD)")

    sim_p = sub.add_parser("simulate", help="Simulate multiple days quickly to verify 7-ep arc wrap & rotation")
    sim_p.add_argument("--days", type=int, default=8, help="Number of days to simulate")
    sim_p.add_argument("--lang", choices=["en", "hi"], default=None, help="Optional single language override")

    sub.add_parser("daemon", help="Run continuously every day until paused or stopped")
    sub.add_parser("start", help="Set automation status to 'running'")
    sub.add_parser("pause", help="Temporarily pause scheduled runs (keeps daemon alive)")
    sub.add_parser("resume", help="Resume paused automation")
    sub.add_parser("stop", help="Stop automation completely (stops daemon cleanly)")
    sub.add_parser("status", help="Show current automation status, active story, and metrics")

    rev_p = sub.add_parser("review", help="Generate a weekly review report (Markdown + HTML)")
    rev_p.add_argument("--notify", action="store_true", help="Send via configured webhook/Telegram/email")

    sub.add_parser("validate-rss", help="Rebuild and validate the Spotify RSS feed XML")
    sub.add_parser("verify-spotify", help="Verify Spotify Web API connection & sync live episodes")

    idea_p = sub.add_parser("queue-idea", help="Queue a custom story title/premise for a future arc")
    idea_p.add_argument("--title", required=True)
    idea_p.add_argument("--taste", required=True, help="Taste profile id from config.toml")
    idea_p.add_argument("--premise", required=True)

    bun_p = sub.add_parser("bundle", help="Export a story as a Spotify for Authors audiobook bundle")
    bun_p.add_argument("story_id", type=int)

    dash_p = sub.add_parser("dashboard", help="Launch the local Weekly Review & Control web dashboard")
    dash_p.add_argument("--host", default=None)
    dash_p.add_argument("--port", type=int, default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(config_path=args.config)
    db = StudioDB(cfg.db_path)

    if args.command == "init":
        cfg.ensure_dirs()
        rss_path = build_rss_feed(cfg, db)
        print(f"Initialized studio at {cfg.root_dir}")
        print(f"Database: {cfg.db_path}")
        print(f"RSS Feed: {rss_path}")
        return 0

    if args.command == "run-once":
        res = run_daily_cycle(
            cfg,
            db,
            force=args.force,
            publish_date=args.date,
            preferred_taste_id=args.taste,
            language=args.lang,
            run_type="manual" if args.force else "daily",
        )
        print(json.dumps({k: v for k, v in res.items() if k not in ("episode", "results")}, indent=2, ensure_ascii=False))
        return 0

    if args.command == "simulate":
        from datetime import date, timedelta

        start_date = date.today()
        for i in range(max(1, args.days)):
            day = (start_date + timedelta(days=i)).isoformat()
            res = run_daily_cycle(cfg, db, force=True, publish_date=day, language=args.lang, run_type="manual")
            print(f"[Day {i + 1} | {day}] {res['message']}")
        return 0

    if args.command in ("start", "resume"):
        db.set_automation_status("running")
        print("Automation status set to: running")
        return 0

    if args.command == "pause":
        db.set_automation_status("paused")
        print("Automation status set to: paused (use `resume` to continue)")
        return 0

    if args.command == "stop":
        db.set_automation_status("stopped")
        print("Automation status set to: stopped (daemon will exit cleanly)")
        return 0

    if args.command == "status":
        active = db.get_active_story()
        info = db.stats()
        info["active_story"] = (
            {
                "id": active["id"],
                "title": active["title"],
                "taste": active["taste_name"],
                "progress": f"{len(db.list_episodes(story_id=active['id']))}/{active['total_episodes']}",
            }
            if active
            else None
        )
        info["rss_feed"] = str(cfg.rss_path)
        info["rss_url"] = f"{cfg.base_url}/feed/rss.xml"
        info["tts_provider"] = cfg.tts.get("provider", "demo_wav")
        info["llm_provider"] = cfg.story.get("provider", "mock")
        print(json.dumps(info, indent=2))
        return 0

    if args.command == "review":
        res = generate_weekly_review(cfg, db, notify=args.notify)
        print(f"Weekly review saved:\n  Markdown: {res['markdown_path']}\n  HTML:     {res['html_path']}")
        if res["notifications"]:
            print(f"  Notifications: {json.dumps(res['notifications'])}")
        return 0

    if args.command == "validate-rss":
        rss_path = build_rss_feed(cfg, db)
        check = validate_rss_feed(rss_path)
        print(json.dumps({"rss_path": str(rss_path), **check}, indent=2))
        return 0 if check["valid"] else 1

    if args.command == "verify-spotify":
        sp = SpotifyClient(cfg)
        result = sp.sync_live_status(db)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "queue-idea":
        idea_id = db.add_queued_idea(args.title, args.taste, args.premise)
        print(f"Queued story idea #{idea_id}: '{args.title}' ({args.taste})")
        return 0

    if args.command == "bundle":
        path = bundle_story_as_audiobook(cfg, db, args.story_id)
        print(f"Audiobook bundle created at: {path}")
        return 0

    if args.command == "daemon":
        run_daemon(cfg, db)
        return 0

    if args.command == "dashboard":
        host = args.host or str(cfg.dashboard.get("host", "127.0.0.1"))
        port = args.port or int(cfg.dashboard.get("port", 8787))
        serve_dashboard(cfg, db, host=host, port=port)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
