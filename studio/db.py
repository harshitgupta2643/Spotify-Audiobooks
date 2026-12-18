"""SQLite persistence for bilingual story arcs, episodes, continuity, analytics/earnings, and control state."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS control_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    taste_id TEXT NOT NULL,
    taste_name TEXT NOT NULL,
    logline TEXT NOT NULL,
    setting TEXT NOT NULL,
    characters_json TEXT NOT NULL DEFAULT '[]',
    arc_outline_json TEXT NOT NULL DEFAULT '[]',
    running_summary TEXT NOT NULL DEFAULT '',
    total_episodes INTEGER NOT NULL DEFAULT 7,
    season_number INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    bundle_path TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    story_id INTEGER NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    episode_number INTEGER NOT NULL,
    global_episode_number INTEGER NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    title TEXT NOT NULL,
    guid TEXT UNIQUE NOT NULL,
    summary TEXT NOT NULL,
    recap_from_previous TEXT NOT NULL DEFAULT '',
    ending_hook TEXT NOT NULL DEFAULT '',
    script_text TEXT NOT NULL,
    word_count INTEGER NOT NULL DEFAULT 0,
    duration_seconds INTEGER NOT NULL DEFAULT 0,
    audio_filename TEXT NOT NULL DEFAULT '',
    audio_mime TEXT NOT NULL DEFAULT 'audio/mpeg',
    audio_bytes INTEGER NOT NULL DEFAULT 0,
    voice_used TEXT NOT NULL DEFAULT '',
    tts_provider TEXT NOT NULL DEFAULT '',
    llm_provider TEXT NOT NULL DEFAULT '',
    publish_date TEXT NOT NULL,
    published_at TEXT NOT NULL,
    publish_status TEXT NOT NULL DEFAULT 'generated',
    spotify_episode_id TEXT DEFAULT '',
    UNIQUE(story_id, episode_number)
);

CREATE TABLE IF NOT EXISTS analytics_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_date TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'all',
    plays INTEGER NOT NULL DEFAULT 0,
    unique_listeners INTEGER NOT NULL DEFAULT 0,
    followers INTEGER NOT NULL DEFAULT 0,
    earnings REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'INR',
    completion_rate REAL NOT NULL DEFAULT 0.0,
    source TEXT NOT NULL DEFAULT 'manual',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episode_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER NOT NULL UNIQUE REFERENCES episodes(id) ON DELETE CASCADE,
    plays INTEGER NOT NULL DEFAULT 0,
    unique_listeners INTEGER NOT NULL DEFAULT 0,
    completion_rate REAL NOT NULL DEFAULT 0.0,
    earnings REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weekly_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_key TEXT UNIQUE NOT NULL,
    markdown_path TEXT NOT NULL,
    html_path TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    reviewed INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE TABLE IF NOT EXISTS queued_ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    taste_id TEXT NOT NULL,
    premise TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


class StudioDB:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            for table, column, coldef in (
                ("stories", "language", "TEXT NOT NULL DEFAULT 'en'"),
                ("episodes", "language", "TEXT NOT NULL DEFAULT 'en'"),
                ("queued_ideas", "language", "TEXT NOT NULL DEFAULT 'en'"),
            ):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if column not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coldef}")
            now = utc_now_iso()
            conn.execute(
                "INSERT OR IGNORE INTO control_state (key, value, updated_at) VALUES ('automation_status', 'running', ?)",
                (now,),
            )

    # --- Control State ---
    def get_control(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM control_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_control(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO control_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, utc_now_iso()),
            )

    def get_automation_status(self) -> str:
        return self.get_control("automation_status", "running")

    def set_automation_status(self, status: str) -> None:
        if status not in ("running", "paused", "stopped"):
            raise ValueError(f"Invalid automation status: {status}")
        self.set_control("automation_status", status)

    # --- Stories ---
    def get_active_story(self, language: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            if language:
                row = conn.execute(
                    "SELECT * FROM stories WHERE status = 'active' AND language = ? ORDER BY id DESC LIMIT 1",
                    (language,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM stories WHERE status = 'active' ORDER BY id DESC LIMIT 1"
                ).fetchone()
            return self._story_from_row(row) if row else None

    def list_active_stories(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*, COUNT(e.id) AS episode_count
                FROM stories s
                LEFT JOIN episodes e ON e.story_id = s.id
                WHERE s.status = 'active'
                GROUP BY s.id
                ORDER BY s.language ASC, s.id DESC
                """
            ).fetchall()
            out = []
            for row in rows:
                d = self._story_from_row(row)
                d["episode_count"] = int(row["episode_count"])
                out.append(d)
            return out

    def get_story(self, story_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
            return self._story_from_row(row) if row else None

    def list_stories(self, limit: int = 50, language: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            where = "WHERE s.language = ?" if language else ""
            params: tuple[Any, ...] = (language, limit) if language else (limit,)
            rows = conn.execute(
                f"""
                SELECT s.*, COUNT(e.id) AS episode_count,
                       COALESCE(SUM(em.plays), 0) AS total_plays,
                       COALESCE(SUM(em.earnings), 0.0) AS total_earnings
                FROM stories s
                LEFT JOIN episodes e ON e.story_id = s.id
                LEFT JOIN episode_metrics em ON em.episode_id = e.id
                {where}
                GROUP BY s.id
                ORDER BY s.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            out = []
            for row in rows:
                d = self._story_from_row(row)
                d["episode_count"] = int(row["episode_count"])
                d["total_plays"] = int(row["total_plays"])
                d["total_earnings"] = round(float(row["total_earnings"]), 2)
                out.append(d)
            return out

    def count_stories(self, language: str | None = None) -> int:
        with self.connect() as conn:
            if language:
                row = conn.execute("SELECT COUNT(*) AS c FROM stories WHERE language = ?", (language,)).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS c FROM stories").fetchone()
            return int(row["c"]) if row else 0

    def last_story_language(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT language FROM stories ORDER BY id DESC LIMIT 1").fetchone()
            return str(row["language"]) if row else None

    def recent_taste_ids(self, limit: int = 5, language: str | None = None) -> list[str]:
        with self.connect() as conn:
            if language:
                rows = conn.execute(
                    "SELECT taste_id FROM stories WHERE language = ? ORDER BY id DESC LIMIT ?",
                    (language, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT taste_id FROM stories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [str(r["taste_id"]) for r in rows]

    def recent_story_titles(self, limit: int = 20) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT title FROM stories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [str(r["title"]) for r in rows]

    def create_story(
        self,
        *,
        slug: str,
        title: str,
        language: str = "en",
        taste_id: str,
        taste_name: str,
        logline: str,
        setting: str,
        characters: list[dict[str, Any]],
        arc_outline: list[str],
        total_episodes: int,
        season_number: int,
    ) -> dict[str, Any]:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO stories (
                    slug, title, language, taste_id, taste_name, logline, setting,
                    characters_json, arc_outline_json, running_summary,
                    total_episodes, season_number, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, 'active', ?)
                """,
                (
                    slug,
                    title,
                    language,
                    taste_id,
                    taste_name,
                    logline,
                    setting,
                    json.dumps(characters, ensure_ascii=False),
                    json.dumps(arc_outline, ensure_ascii=False),
                    total_episodes,
                    season_number,
                    utc_now_iso(),
                ),
            )
            story_id = int(cur.lastrowid)
        story = self.get_story(story_id)
        assert story is not None
        return story

    def update_story_summary(self, story_id: int, running_summary: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE stories SET running_summary = ? WHERE id = ?", (running_summary, story_id))

    def complete_story(self, story_id: int, bundle_path: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE stories SET status = 'completed', completed_at = ?, bundle_path = ? WHERE id = ?",
                (utc_now_iso(), bundle_path, story_id),
            )

    def set_story_bundle_path(self, story_id: int, bundle_path: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE stories SET bundle_path = ? WHERE id = ?", (bundle_path, story_id))

    def delete_story(self, story_id: int) -> None:
        """Permanently remove a story and its episode/episode-metric rows."""
        with self.connect() as conn:
            conn.execute("DELETE FROM stories WHERE id = ?", (story_id,))

    def refresh_story_after_episode_delete(self, story_id: int) -> None:
        """Reopen an incomplete story and rebuild its continuity summary after removal."""
        with self.connect() as conn:
            story = conn.execute(
                "SELECT total_episodes FROM stories WHERE id = ?", (story_id,)
            ).fetchone()
            if not story:
                return
            row = conn.execute(
                "SELECT episode_number, summary, ending_hook FROM episodes WHERE story_id = ? "
                "ORDER BY episode_number DESC LIMIT 1",
                (story_id,),
            ).fetchone()
            count = int(conn.execute(
                "SELECT COUNT(*) AS c FROM episodes WHERE story_id = ?", (story_id,)
            ).fetchone()["c"])
            is_complete = count >= int(story["total_episodes"])
            summary = ""
            if row:
                summary = " ".join(part for part in (str(row["summary"]), str(row["ending_hook"])) if part).strip()
            conn.execute(
                "UPDATE stories SET status = ?, completed_at = ?, bundle_path = ?, running_summary = ? WHERE id = ?",
                ("completed" if is_complete else "active", utc_now_iso() if is_complete else None,
                 "" if not is_complete else "", summary, story_id),
            )

    @staticmethod
    def _story_from_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["characters"] = json.loads(d.get("characters_json") or "[]")
        d["arc_outline"] = json.loads(d.get("arc_outline_json") or "[]")
        return d

    # --- Episodes ---
    def list_episodes(
        self,
        story_id: int | None = None,
        language: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if story_id is not None:
                rows = conn.execute(
                    """
                    SELECT e.*, s.title AS story_title, s.slug AS story_slug,
                           s.taste_id, s.taste_name, s.season_number, s.total_episodes,
                           COALESCE(em.plays, 0) AS plays,
                           COALESCE(em.earnings, 0.0) AS earnings,
                           COALESCE(em.completion_rate, 0.0) AS completion_rate
                    FROM episodes e
                    JOIN stories s ON s.id = e.story_id
                    LEFT JOIN episode_metrics em ON em.episode_id = e.id
                    WHERE e.story_id = ?
                    ORDER BY e.episode_number ASC
                    """,
                    (story_id,),
                ).fetchall()
            else:
                where = "WHERE e.language = ?" if language else ""
                params: tuple[Any, ...] = (language, limit) if language else (limit,)
                rows = conn.execute(
                    f"""
                    SELECT e.*, s.title AS story_title, s.slug AS story_slug,
                           s.taste_id, s.taste_name, s.season_number, s.total_episodes,
                           COALESCE(em.plays, 0) AS plays,
                           COALESCE(em.earnings, 0.0) AS earnings,
                           COALESCE(em.completion_rate, 0.0) AS completion_rate
                    FROM episodes e
                    JOIN stories s ON s.id = e.story_id
                    LEFT JOIN episode_metrics em ON em.episode_id = e.id
                    {where}
                    ORDER BY e.global_episode_number DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
            return [dict(r) for r in rows]

    def get_episode(self, episode_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT e.*, s.title AS story_title, s.slug AS story_slug,
                       s.taste_id, s.taste_name, s.season_number, s.total_episodes
                FROM episodes e
                JOIN stories s ON s.id = e.story_id
                WHERE e.id = ?
                """,
                (episode_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_last_episode_for_story(self, story_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM episodes WHERE story_id = ? ORDER BY episode_number DESC LIMIT 1",
                (story_id,),
            ).fetchone()
            return dict(row) if row else None

    def next_global_episode_number(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(global_episode_number) AS m FROM episodes").fetchone()
            return (int(row["m"]) if row and row["m"] is not None else 0) + 1

    def has_episode_for_date(self, publish_date: str, language: str | None = None) -> bool:
        with self.connect() as conn:
            if language:
                row = conn.execute(
                    "SELECT 1 FROM episodes WHERE publish_date = ? AND language = ? LIMIT 1",
                    (publish_date, language),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM episodes WHERE publish_date = ? LIMIT 1", (publish_date,)
                ).fetchone()
            return row is not None

    def create_episode(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO episodes (
                    story_id, episode_number, global_episode_number, language, title, guid,
                    summary, recap_from_previous, ending_hook, script_text,
                    word_count, duration_seconds, audio_filename, audio_mime,
                    audio_bytes, voice_used, tts_provider, llm_provider,
                    publish_date, published_at, publish_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["story_id"],
                    data["episode_number"],
                    data["global_episode_number"],
                    data.get("language", "en"),
                    data["title"],
                    data["guid"],
                    data["summary"],
                    data.get("recap_from_previous", ""),
                    data.get("ending_hook", ""),
                    data["script_text"],
                    data.get("word_count", 0),
                    data.get("duration_seconds", 0),
                    data.get("audio_filename", ""),
                    data.get("audio_mime", "audio/mpeg"),
                    data.get("audio_bytes", 0),
                    data.get("voice_used", ""),
                    data.get("tts_provider", ""),
                    data.get("llm_provider", ""),
                    data["publish_date"],
                    data.get("published_at", utc_now_iso()),
                    data.get("publish_status", "generated"),
                ),
            )
            ep_id = int(cur.lastrowid)
        ep = self.get_episode(ep_id)
        assert ep is not None
        return ep

    def update_episode_regeneration(self, episode_id: int, data: dict[str, Any]) -> None:
        """Replace generated content for an existing episode while retaining its number/GUID."""
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE episodes SET title = ?, summary = ?, recap_from_previous = ?, ending_hook = ?,
                    script_text = ?, word_count = ?, duration_seconds = ?, audio_filename = ?,
                    audio_mime = ?, audio_bytes = ?, voice_used = ?, tts_provider = ?,
                    llm_provider = ?, published_at = ?, publish_status = 'generated', spotify_episode_id = ''
                WHERE id = ?
                """,
                (
                    data["title"], data["summary"], data.get("recap_from_previous", ""),
                    data.get("ending_hook", ""), data["script_text"], data.get("word_count", 0),
                    data.get("duration_seconds", 0), data.get("audio_filename", ""),
                    data.get("audio_mime", "audio/mpeg"), data.get("audio_bytes", 0),
                    data.get("voice_used", ""), data.get("tts_provider", ""),
                    data.get("llm_provider", ""), data.get("published_at", utc_now_iso()), episode_id,
                ),
            )
            conn.execute("DELETE FROM episode_metrics WHERE episode_id = ?", (episode_id,))

    def delete_episode_and_following(self, episode_id: int) -> list[dict[str, Any]]:
        """Remove an episode and later chapters, keeping the remaining arc sequential."""
        with self.connect() as conn:
            target = conn.execute(
                "SELECT story_id, episode_number FROM episodes WHERE id = ?", (episode_id,)
            ).fetchone()
            if not target:
                return []
            rows = conn.execute(
                "SELECT id, audio_filename FROM episodes WHERE story_id = ? AND episode_number >= ?",
                (target["story_id"], target["episode_number"]),
            ).fetchall()
            conn.execute(
                "DELETE FROM episodes WHERE story_id = ? AND episode_number >= ?",
                (target["story_id"], target["episode_number"]),
            )
            return [dict(row) for row in rows]

    def mark_episode_publish_status(self, episode_id: int, status: str, spotify_episode_id: str = "") -> None:
        with self.connect() as conn:
            if spotify_episode_id:
                conn.execute(
                    "UPDATE episodes SET publish_status = ?, spotify_episode_id = ? WHERE id = ?",
                    (status, spotify_episode_id, episode_id),
                )
            else:
                conn.execute("UPDATE episodes SET publish_status = ? WHERE id = ?", (status, episode_id))

    def episodes_since(self, since_iso: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, s.title AS story_title, s.taste_name, s.total_episodes, s.status AS story_status
                FROM episodes e
                JOIN stories s ON s.id = e.story_id
                WHERE e.published_at >= ?
                ORDER BY e.published_at ASC
                """,
                (since_iso,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Analytics, Earnings, Views & Followers ---
    def add_analytics_snapshot(
        self,
        *,
        snapshot_date: str,
        language: str = "all",
        plays: int = 0,
        unique_listeners: int = 0,
        followers: int = 0,
        earnings: float = 0.0,
        currency: str = "INR",
        completion_rate: float = 0.0,
        source: str = "manual",
        notes: str = "",
    ) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO analytics_snapshots (
                    snapshot_date, language, plays, unique_listeners, followers,
                    earnings, currency, completion_rate, source, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_date,
                    language,
                    int(plays),
                    int(unique_listeners),
                    int(followers),
                    float(earnings),
                    currency.upper(),
                    float(completion_rate),
                    source,
                    notes,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def list_analytics_snapshots(self, limit: int = 60) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM analytics_snapshots ORDER BY snapshot_date ASC, id ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_episode_metric(
        self,
        *,
        episode_id: int,
        plays: int = 0,
        unique_listeners: int = 0,
        completion_rate: float = 0.0,
        earnings: float = 0.0,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO episode_metrics (episode_id, plays, unique_listeners, completion_rate, earnings, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    plays = excluded.plays,
                    unique_listeners = excluded.unique_listeners,
                    completion_rate = excluded.completion_rate,
                    earnings = excluded.earnings,
                    updated_at = excluded.updated_at
                """,
                (episode_id, int(plays), int(unique_listeners), float(completion_rate), float(earnings), utc_now_iso()),
            )

    def analytics_summary(self, currency: str = "INR") -> dict[str, Any]:
        with self.connect() as conn:
            snaps = [dict(r) for r in conn.execute("SELECT * FROM analytics_snapshots ORDER BY snapshot_date ASC, id ASC").fetchall()]
            total_plays_snap = sum(int(s["plays"]) for s in snaps)
            total_earnings_snap = sum(float(s["earnings"]) for s in snaps)
            total_listeners_snap = sum(int(s["unique_listeners"]) for s in snaps)
            latest_followers = 0
            latest_source = "none"
            latest_by_lang: dict[str, dict[str, Any]] = {}
            for s in snaps:
                lang = s["language"]
                if lang == "all":
                    latest_followers = int(s["followers"])
                else:
                    latest_by_lang[lang] = s
                latest_source = s["source"]
            if latest_followers == 0 and latest_by_lang:
                latest_followers = sum(int(v["followers"]) for v in latest_by_lang.values())

            comp_vals = [float(s["completion_rate"]) for s in snaps if float(s["completion_rate"]) > 0]
            avg_completion = round(sum(comp_vals) / len(comp_vals), 1) if comp_vals else 0.0

            lang_rows = conn.execute(
                """
                SELECT language, COUNT(*) AS eps, COALESCE(SUM(duration_seconds), 0) AS sec,
                       COALESCE(SUM(word_count), 0) AS words
                FROM episodes GROUP BY language
                """
            ).fetchall()
            by_language: dict[str, dict[str, Any]] = {
                "en": {"episodes": 0, "minutes": 0.0, "words": 0, "plays": 0, "earnings": 0.0, "followers": 0},
                "hi": {"episodes": 0, "minutes": 0.0, "words": 0, "plays": 0, "earnings": 0.0, "followers": 0},
            }
            for lr in lang_rows:
                k = str(lr["language"])
                by_language.setdefault(k, {"episodes": 0, "minutes": 0.0, "words": 0, "plays": 0, "earnings": 0.0, "followers": 0})
                by_language[k]["episodes"] = int(lr["eps"])
                by_language[k]["minutes"] = round(int(lr["sec"]) / 60.0, 1)
                by_language[k]["words"] = int(lr["words"])
            for s in snaps:
                k = str(s["language"])
                if k in by_language:
                    by_language[k]["plays"] += int(s["plays"])
                    by_language[k]["earnings"] = round(by_language[k]["earnings"] + float(s["earnings"]), 2)
                    by_language[k]["followers"] = int(s["followers"])

            ep_totals = conn.execute(
                "SELECT COALESCE(SUM(plays),0) AS p, COALESCE(SUM(earnings),0.0) AS e FROM episode_metrics"
            ).fetchone()
            plays_total = max(total_plays_snap, int(ep_totals["p"] or 0))
            earnings_total = round(max(total_earnings_snap, float(ep_totals["e"] or 0.0)), 2)
            rpm = round((earnings_total / plays_total) * 1000.0, 2) if plays_total > 0 else 0.0

            return {
                "currency": currency,
                "has_data": bool(snaps) or int(ep_totals["p"] or 0) > 0,
                "total_plays": plays_total,
                "total_unique_listeners": total_listeners_snap,
                "followers": latest_followers,
                "total_earnings": earnings_total,
                "rpm_per_1k": rpm,
                "avg_completion_rate": avg_completion,
                "latest_source": latest_source,
                "snapshots_count": len(snaps),
                "by_language": by_language,
                "timeline": snaps[-30:],
            }

    # --- Queued User Story Ideas ---
    def add_queued_idea(self, title: str, taste_id: str, premise: str, language: str = "en") -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO queued_ideas (title, language, taste_id, premise, used, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (title, language, taste_id, premise, utc_now_iso()),
            )
            return int(cur.lastrowid)

    def list_queued_ideas(self, include_used: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if include_used:
                rows = conn.execute("SELECT * FROM queued_ideas ORDER BY used ASC, id ASC").fetchall()
            else:
                rows = conn.execute("SELECT * FROM queued_ideas WHERE used = 0 ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def pop_next_queued_idea(self, language: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            if language:
                row = conn.execute(
                    "SELECT * FROM queued_ideas WHERE used = 0 AND language = ? ORDER BY id ASC LIMIT 1",
                    (language,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM queued_ideas WHERE used = 0 ORDER BY id ASC LIMIT 1"
                ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE queued_ideas SET used = 1 WHERE id = ?", (row["id"],))
            return dict(row)

    # --- Runs ---
    def log_run(self, run_type: str, status: str, message: str, details: dict[str, Any] | None = None) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (run_type, status, message, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (run_type, status, message, json.dumps(details or {}, ensure_ascii=False), utc_now_iso()),
            )
            return int(cur.lastrowid)

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.get("details_json") or "{}")
                out.append(d)
            return out

    # --- Weekly Reviews ---
    def save_weekly_review(
        self, week_key: str, markdown_path: str, html_path: str, summary: dict[str, Any]
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO weekly_reviews (week_key, markdown_path, html_path, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(week_key) DO UPDATE SET
                    markdown_path = excluded.markdown_path,
                    html_path = excluded.html_path,
                    summary_json = excluded.summary_json,
                    created_at = excluded.created_at
                """,
                (week_key, markdown_path, html_path, json.dumps(summary, ensure_ascii=False), now),
            )
            row = conn.execute("SELECT * FROM weekly_reviews WHERE week_key = ?", (week_key,)).fetchone()
            return self._review_from_row(row)

    def list_weekly_reviews(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM weekly_reviews ORDER BY week_key DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._review_from_row(r) for r in rows]

    def mark_weekly_review_done(self, week_key: str, notes: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE weekly_reviews SET reviewed = 1, notes = ?, reviewed_at = ? WHERE week_key = ?",
                (notes, utc_now_iso(), week_key),
            )

    @staticmethod
    def _review_from_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["summary"] = json.loads(d.get("summary_json") or "{}")
        return d

    # --- Overview Stats ---
    def stats(self, currency: str = "INR") -> dict[str, Any]:
        with self.connect() as conn:
            total_stories = int(conn.execute("SELECT COUNT(*) AS c FROM stories").fetchone()["c"])
            completed_stories = int(
                conn.execute("SELECT COUNT(*) AS c FROM stories WHERE status = 'completed'").fetchone()["c"]
            )
            total_episodes = int(conn.execute("SELECT COUNT(*) AS c FROM episodes").fetchone()["c"])
            en_episodes = int(
                conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE language = 'en'").fetchone()["c"]
            )
            hi_episodes = int(
                conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE language = 'hi'").fetchone()["c"]
            )
            total_duration = int(
                conn.execute("SELECT COALESCE(SUM(duration_seconds), 0) AS s FROM episodes").fetchone()["s"]
            )
            synced_episodes = int(
                conn.execute("SELECT COUNT(*) AS c FROM episodes WHERE publish_status = 'synced'").fetchone()["c"]
            )
            error_runs = int(
                conn.execute("SELECT COUNT(*) AS c FROM runs WHERE status = 'error'").fetchone()["c"]
            )
            pending_reviews = int(
                conn.execute("SELECT COUNT(*) AS c FROM weekly_reviews WHERE reviewed = 0").fetchone()["c"]
            )
        analytics = self.analytics_summary(currency=currency)
        return {
            "automation_status": self.get_automation_status(),
            "total_stories": total_stories,
            "completed_stories": completed_stories,
            "total_episodes": total_episodes,
            "en_episodes": en_episodes,
            "hi_episodes": hi_episodes,
            "total_duration_minutes": round(total_duration / 60.0, 1),
            "synced_episodes": synced_episodes,
            "error_runs": error_runs,
            "pending_reviews": pending_reviews,
            "total_plays": analytics["total_plays"],
            "followers": analytics["followers"],
            "total_earnings": analytics["total_earnings"],
            "currency": currency,
        }
