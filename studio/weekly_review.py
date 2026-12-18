"""Weekly Review Digest generator (Markdown + HTML + optional notification dispatch)."""

from __future__ import annotations

import html
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from studio.config import StudioConfig
from studio.db import StudioDB
from studio.notifier import send_weekly_notifications
from studio.rss import validate_rss_feed


def current_week_key(now: datetime | None = None) -> str:
    dt = now or datetime.now()
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def generate_weekly_review(
    cfg: StudioConfig,
    db: StudioDB,
    *,
    days: int = 7,
    notify: bool = False,
) -> dict[str, Any]:
    """Generate Markdown and HTML weekly review reports summarizing the past 7 days."""
    cfg.ensure_dirs()
    now_utc = datetime.now(timezone.utc)
    since_iso = (now_utc - timedelta(days=days)).replace(microsecond=0).isoformat()
    week_key = current_week_key()

    recent_eps = db.episodes_since(since_iso)
    all_stories = db.list_stories(limit=50)
    active_story = db.get_active_story()
    completed_this_week = [
        s for s in all_stories if s.get("completed_at") and s["completed_at"] >= since_iso
    ]
    recent_runs = db.list_runs(limit=100)
    errors = [r for r in recent_runs if r["status"] == "error" and r["created_at"] >= since_iso]
    rss_check = validate_rss_feed(cfg.rss_path)

    taste_counts = Counter(ep.get("taste_name", "Unknown") for ep in recent_eps)
    lang_counts = Counter(ep.get("language", "en") for ep in recent_eps)
    total_words = sum(int(ep.get("word_count", 0)) for ep in recent_eps)
    total_minutes = round(sum(int(ep.get("duration_seconds", 0)) for ep in recent_eps) / 60.0, 1)
    synced_count = sum(1 for ep in recent_eps if ep.get("publish_status") == "synced")
    analytics = db.analytics_summary(currency=cfg.currency)

    summary: dict[str, Any] = {
        "week_key": week_key,
        "generated_at": now_utc.replace(microsecond=0).isoformat(),
        "automation_status": db.get_automation_status(),
        "episodes_published": len(recent_eps),
        "episodes_en": lang_counts.get("en", 0),
        "episodes_hi": lang_counts.get("hi", 0),
        "episodes_synced_on_spotify": synced_count,
        "total_words": total_words,
        "total_minutes": total_minutes,
        "stories_completed": len(completed_this_week),
        "active_story_title": active_story["title"] if active_story else None,
        "active_story_progress": (
            f"{len(db.list_episodes(story_id=active_story['id']))}/{active_story['total_episodes']}"
            if active_story
            else "None (new story starts on next run)"
        ),
        "taste_breakdown": dict(taste_counts),
        "total_earnings": analytics["total_earnings"],
        "currency": cfg.currency,
        "total_plays": analytics["total_plays"],
        "followers": analytics["followers"],
        "error_count": len(errors),
        "rss_valid": rss_check["valid"],
        "rss_items": rss_check["item_count"],
        "rss_issues": rss_check["issues"],
    }

    md_lines = [
        f"# Weekly Audiobook Studio Review — {week_key}",
        "",
        f"- **Automation Status:** `{summary['automation_status']}`",
        f"- **Episodes Produced (last {days} days):** {len(recent_eps)} (EN: {summary['episodes_en']} / HI: {summary['episodes_hi']})",
        f"- **Total Spoken Content:** {total_words:,} words (~{total_minutes} min)",
        f"- **Tracked Performance:** {summary['currency']} {summary['total_earnings']:,.2f} earnings | {summary['total_plays']:,} plays/views | {summary['followers']:,} followers",
        f"- **Spotify Live-Synced:** {synced_count}/{len(recent_eps)}",
        f"- **Stories Completed This Week:** {len(completed_this_week)}",
        f"- **Active Story:** {summary['active_story_title'] or 'None'} ({summary['active_story_progress']})",
        f"- **RSS Feed Status:** {'VALID' if rss_check['valid'] else 'NEEDS ATTENTION'} ({rss_check['item_count']} episodes)",
        f"- **Errors Logged:** {len(errors)}",
        "",
        "## Listener Taste Mix",
    ]
    if taste_counts:
        for genre, count in taste_counts.most_common():
            md_lines.append(f"- **{genre}:** {count} episode(s)")
    else:
        md_lines.append("- No episodes generated yet in this window.")

    md_lines.extend(["", "## Episodes This Week"])
    if recent_eps:
        for ep in recent_eps:
            md_lines.append(
                f"- **{ep['publish_date']}** — *{ep['story_title']}* Ep {ep['episode_number']}/{ep['total_episodes']}: "
                f"{ep['title']} (`{ep['publish_status']}`, {ep['word_count']} words)"
            )
    else:
        md_lines.append("- None yet.")

    md_lines.extend(["", "## Completed Audiobook Bundles (Spotify for Authors Ready)"])
    if completed_this_week:
        for s in completed_this_week:
            md_lines.append(f"- **{s['title']}** ({s['taste_name']}) → `{s.get('bundle_path', '')}`")
    else:
        md_lines.append("- No stories completed in this window.")

    if errors:
        md_lines.extend(["", "## Errors to Inspect"])
        for err in errors[:10]:
            md_lines.append(f"- `{err['created_at']}` [{err['run_type']}] {err['message']}")

    if rss_check["issues"]:
        md_lines.extend(["", "## RSS Feed Warnings"])
        for issue in rss_check["issues"]:
            md_lines.append(f"- {issue}")

    md_lines.extend(
        [
            "",
            "## Weekly Action Checklist",
            "- [ ] Skim episode titles & scripts in the local dashboard",
            "- [ ] Queue any custom story title/theme ideas for next week",
            "- [ ] Upload any newly completed 7-episode bundles to Spotify for Authors (optional; remember to check digital-voice disclosure)",
            "- [ ] Keep automation running (or pause/stop anytime from the dashboard or CLI)",
        ]
    )

    markdown_text = "\n".join(md_lines) + "\n"
    md_path = cfg.reports_dir / f"weekly_{week_key}.md"
    html_path = cfg.reports_dir / f"weekly_{week_key}.html"
    md_path.write_text(markdown_text, encoding="utf-8")

    html_doc = _render_review_html(summary, recent_eps, completed_this_week, errors)
    html_path.write_text(html_doc, encoding="utf-8")

    review_record = db.save_weekly_review(
        week_key=week_key,
        markdown_path=str(md_path),
        html_path=str(html_path),
        summary=summary,
    )

    notify_results = {}
    if notify:
        notify_results = send_weekly_notifications(
            cfg,
            subject=f"Spotify Audiobook Studio — Weekly Review {week_key}",
            summary_text=markdown_text,
        )

    db.log_run(
        "weekly_review",
        "success",
        f"Generated weekly review {week_key}",
        {"md_path": str(md_path), "notifications": notify_results},
    )
    return {
        "review": review_record,
        "summary": summary,
        "markdown_path": str(md_path),
        "html_path": str(html_path),
        "notifications": notify_results,
    }


def _render_review_html(
    summary: dict[str, Any],
    episodes: list[dict[str, Any]],
    completed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> str:
    ep_rows = "".join(
        f"<tr><td>{html.escape(ep['publish_date'])}</td>"
        f"<td>{html.escape(ep['story_title'])}</td>"
        f"<td>{ep['episode_number']}/{ep['total_episodes']}</td>"
        f"<td>{html.escape(ep['title'])}</td>"
        f"<td>{html.escape(ep['taste_name'])}</td>"
        f"<td>{html.escape(ep['publish_status'])}</td></tr>"
        for ep in episodes
    ) or "<tr><td colspan='6'>No episodes this week.</td></tr>"

    completed_items = "".join(
        f"<li><strong>{html.escape(s['title'])}</strong> ({html.escape(s['taste_name'])}) — <code>{html.escape(s.get('bundle_path', ''))}</code></li>"
        for s in completed
    ) or "<li>No stories completed this week.</li>"

    error_items = "".join(
        f"<li><code>{html.escape(e['created_at'])}</code> {html.escape(e['message'])}</li>"
        for e in errors[:10]
    ) or "<li>No errors logged.</li>"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Weekly Review {html.escape(summary['week_key'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background:#0b1120; color:#e2e8f0; margin:0; padding:32px; }}
  .wrap {{ max-width:960px; margin:0 auto; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; margin:20px 0; }}
  .card {{ background:#111c33; border:1px solid #1e293b; border-radius:12px; padding:16px; }}
  .num {{ font-size:28px; font-weight:700; color:#1db954; }}
  .label {{ font-size:12px; color:#94a3b8; text-transform:uppercase; letter-spacing:0.06em; }}
  table {{ width:100%; border-collapse:collapse; background:#111c33; border-radius:12px; overflow:hidden; margin-top:12px; }}
  th, td {{ padding:10px 12px; border-bottom:1px solid #1e293b; text-align:left; font-size:14px; }}
  th {{ color:#94a3b8; font-size:12px; text-transform:uppercase; }}
  h2 {{ margin-top:28px; }}
  code {{ background:#0f172a; padding:2px 6px; border-radius:6px; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Weekly Audiobook Review — {html.escape(summary['week_key'])}</h1>
  <p>Automation status: <strong>{html.escape(summary['automation_status'])}</strong> &bull; RSS Valid: <strong>{'Yes' if summary['rss_valid'] else 'No'}</strong> ({summary['rss_items']} total items)</p>
  <div class="grid">
    <div class="card"><div class="label">Episodes Published</div><div class="num">{summary['episodes_published']}</div></div>
    <div class="card"><div class="label">Audio Minutes</div><div class="num">{summary['total_minutes']}</div></div>
    <div class="card"><div class="label">Stories Completed</div><div class="num">{summary['stories_completed']}</div></div>
    <div class="card"><div class="label">Errors</div><div class="num">{summary['error_count']}</div></div>
  </div>
  <p><strong>Active Story:</strong> {html.escape(str(summary['active_story_title'] or 'None'))} ({html.escape(str(summary['active_story_progress']))})</p>
  <h2>Episodes Produced</h2>
  <table>
    <thead><tr><th>Date</th><th>Story</th><th>Ep</th><th>Title</th><th>Taste</th><th>Status</th></tr></thead>
    <tbody>{ep_rows}</tbody>
  </table>
  <h2>Completed Audiobook Packages</h2>
  <ul>{completed_items}</ul>
  <h2>Errors</h2>
  <ul>{error_items}</ul>
</div>
</body>
</html>
"""
