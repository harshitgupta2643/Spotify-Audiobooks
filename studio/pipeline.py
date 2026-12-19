"""End-to-end bilingual (English & Hindi) daily automation pipeline."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from studio.audiobook_bundler import bundle_story_as_audiobook
from studio.config import StudioConfig
from studio.db import StudioDB
from studio.publisher import sync_published_feed
from studio.rss import build_rss_feed, validate_rss_feed
from studio.spotify_client import SpotifyClient
from studio.story_engine import StoryEngine
from studio.tts import TTSEngine


def _target_languages_for_run(cfg: StudioConfig, db: StudioDB, explicit_language: str | None) -> list[str]:
    if explicit_language:
        return [explicit_language.lower()]
    mode = cfg.language_mode
    if mode == "both":
        return list(cfg.enabled_languages)
    if mode == "alternate":
        last_lang = db.last_story_language()
        # Keep running the active story's language until its 7-episode arc completes
        active = db.get_active_story()
        if active:
            return [str(active.get("language", "en"))]
        return ["hi" if last_lang == "en" else "en"]
    return [mode]


def run_daily_cycle(
    cfg: StudioConfig,
    db: StudioDB,
    *,
    force: bool = False,
    publish_date: str | None = None,
    preferred_taste_id: str | None = None,
    language: str | None = None,
    run_type: str = "daily",
) -> dict[str, Any]:
    """Run one daily cycle for English, Hindi, or both according to `[languages].mode`."""
    status = db.get_automation_status()
    if status in ("paused", "stopped") and not force:
        msg = f"Skipped {run_type} run because automation status is '{status}'."
        db.log_run(run_type, "skipped", msg, {"status": status})
        return {"ran": False, "reason": status, "message": msg, "results": []}

    day_str = publish_date or date.today().isoformat()
    langs = _target_languages_for_run(cfg, db, language)

    results: list[dict[str, Any]] = []
    skipped: list[str] = []
    authors_only = str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors"
    engine = StoryEngine(cfg, db)
    tts = TTSEngine(cfg)

    try:
        for lang in langs:
            if cfg.schedule.get("one_episode_per_day", True) and not force and db.has_episode_for_date(day_str, language=lang):
                skipped.append(lang)
                continue

            story, created_new_story = engine.ensure_active_story(
                language=lang, preferred_taste_id=preferred_taste_id
            )
            ep_payload, ep_num, is_finale, taste = engine.generate_next_episode_script(story)

            global_num = db.next_global_episode_number()
            stem = cfg.audio_dir / f"{story['slug']}_ep{ep_num:02d}_g{global_num:04d}"
            script_text = str(ep_payload["script_text"]).strip()
            audio = tts.synthesize(text=script_text, output_stem=stem, taste=taste, language=lang)

            ep_title = str(ep_payload.get("episode_title", f"Chapter {ep_num}")).strip()
            guid = f"urn:uuid:{uuid.uuid4()}"
            published_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

            episode = db.create_episode(
                {
                    "story_id": story["id"],
                    "episode_number": ep_num,
                    "global_episode_number": global_num,
                    "language": lang,
                    "title": ep_title,
                    "guid": guid,
                    "summary": str(ep_payload.get("summary", "")).strip(),
                    "recap_from_previous": str(ep_payload.get("recap_from_previous", "")).strip(),
                    "ending_hook": str(ep_payload.get("ending_hook", "")).strip(),
                    "script_text": script_text,
                    "word_count": len(script_text.split()),
                    "duration_seconds": audio.duration_seconds,
                    "audio_filename": audio.audio_filename,
                    "audio_mime": audio.mime_type,
                    "audio_bytes": audio.size_bytes,
                    "voice_used": audio.voice_used,
                    "tts_provider": audio.provider_used,
                    "llm_provider": engine.llm.provider,
                    "publish_date": day_str,
                    "published_at": published_at,
                    "publish_status": "generated",
                }
            )

            running_summary = str(ep_payload.get("updated_running_summary", "")).strip()
            if running_summary:
                db.update_story_summary(story["id"], running_summary)

            bundle_path = ""
            if is_finale:
                bundle_dir = bundle_story_as_audiobook(cfg, db, story["id"])
                bundle_path = str(bundle_dir)
                db.complete_story(story["id"], bundle_path=bundle_path)

            if authors_only:
                rss_path = None
                rss_check = {"valid": False, "skipped": True}
                publish_result = {
                    "mode": "spotify_authors",
                    "synced": False,
                    "note": "Chapters remain local; upload the completed story bundle manually in Spotify for Authors.",
                }
            else:
                rss_path = build_rss_feed(cfg, db)
                rss_check = validate_rss_feed(rss_path)
                publish_result = sync_published_feed(cfg, new_audio_path=audio.audio_path)
                if publish_result.get("synced"):
                    db.mark_episode_publish_status(episode["id"], "rss_published")

            lang_tag = "HI" if lang == "hi" else "EN"
            msg = (
                f"[{lang_tag}] '{story['title']}' Ep {ep_num}/{story['total_episodes']}: "
                f"{ep_title} ({audio.duration_seconds}s via {audio.voice_used})"
                + (
                    " [COMPLETE AUDIOBOOK BUNDLE READY FOR SPOTIFY FOR AUTHORS]"
                    if is_finale and authors_only
                    else " [COMPLETE & BUNDLED]" if is_finale else ""
                )
            )
            item_res = {
                "language": lang,
                "story_id": story["id"],
                "story_title": story["title"],
                "created_new_story": created_new_story,
                "episode_id": episode["id"],
                "episode_number": ep_num,
                "total_episodes": story["total_episodes"],
                "is_finale": is_finale,
                "bundle_path": bundle_path,
                "audio_file": str(audio.audio_path),
                "duration_seconds": audio.duration_seconds,
                "voice_used": audio.voice_used,
                "rss_path": str(rss_path) if rss_path else "",
                "rss_valid": rss_check["valid"],
                "publish": publish_result,
                "episode": episode,
                "message": msg,
            }
            db.log_run(
                run_type,
                "success",
                msg,
                {k: v for k, v in item_res.items() if k != "episode"},
            )
            results.append(item_res)

        if not results:
            msg = f"Already published for {day_str} ({', '.join(skipped)}). Skipping duplicate run."
            db.log_run(run_type, "skipped", msg, {"publish_date": day_str, "skipped": skipped})
            return {"ran": False, "reason": "already_published_today", "message": msg, "results": []}

        # Optional Spotify catalog sync is for podcast feeds, not audiobook-only publishing.
        spotify_sync: dict[str, Any] = {"checked": False}
        sp = SpotifyClient(cfg)
        if not authors_only and sp.is_configured:
            try:
                spotify_sync = sp.sync_live_status(db)
            except Exception as sp_exc:
                spotify_sync = {"checked": False, "error": str(sp_exc)}

        first = results[0]
        combined_msg = " | ".join(r["message"] for r in results)
        return {
            "ran": True,
            "message": combined_msg,
            "results": results,
            "spotify_sync": spotify_sync,
            # Convenience top-level fields referencing the first generated episode
            "story_id": first["story_id"],
            "story_title": first["story_title"],
            "episode_number": first["episode_number"],
            "is_finale": first["is_finale"],
            "bundle_path": first["bundle_path"],
            "episode": first["episode"],
        }

    except Exception as exc:
        err_msg = f"Daily cycle failed: {exc}"
        db.log_run(run_type, "error", err_msg, {"publish_date": day_str})
        raise


def regenerate_episode(cfg: StudioConfig, db: StudioDB, episode_id: int) -> dict[str, Any]:
    """Regenerate audio/script for an existing episode while preserving its feed GUID."""
    existing = db.get_episode(episode_id)
    if not existing:
        raise ValueError(f"Episode {episode_id} was not found.")
    story = db.get_story(int(existing["story_id"]))
    if not story:
        raise ValueError("The episode's story was not found.")

    previous_episode = next(
        (
            ep for ep in reversed(db.list_episodes(story_id=int(story["id"])))
            if int(ep["episode_number"]) < int(existing["episode_number"])
        ),
        None,
    )
    engine = StoryEngine(cfg, db)
    payload, ep_num, is_finale, taste = engine.generate_episode_script(
        story, int(existing["episode_number"]), previous_episode=previous_episode
    )
    script_text = str(payload["script_text"]).strip()
    regen_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    stem = cfg.audio_dir / (
        f"{story['slug']}_ep{ep_num:02d}_g{int(existing['global_episode_number']):04d}_regen{regen_tag}"
    )
    audio = TTSEngine(cfg).synthesize(
        text=script_text, output_stem=stem, taste=taste, language=str(story["language"])
    )
    db.update_episode_regeneration(
        episode_id,
        {
            "title": str(payload.get("episode_title", existing["title"])).strip(),
            "summary": str(payload.get("summary", "")).strip(),
            "recap_from_previous": str(payload.get("recap_from_previous", "")).strip(),
            "ending_hook": str(payload.get("ending_hook", "")).strip(),
            "script_text": script_text,
            "word_count": len(script_text.split()),
            "duration_seconds": audio.duration_seconds,
            "audio_filename": audio.audio_filename,
            "audio_mime": audio.mime_type,
            "audio_bytes": audio.size_bytes,
            "voice_used": audio.voice_used,
            "tts_provider": audio.provider_used,
            "llm_provider": engine.llm.provider,
            "published_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        },
    )

    authors_only = str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors"
    current_eps = db.list_episodes(story_id=int(story["id"]))
    if len(current_eps) >= int(story["total_episodes"]):
        bundle_dir = bundle_story_as_audiobook(cfg, db, int(story["id"]))
        db.complete_story(int(story["id"]), bundle_path=str(bundle_dir))
    else:
        latest = db.get_last_episode_for_story(int(story["id"]))
        if latest and int(latest["id"]) == episode_id:
            db.update_story_summary(int(story["id"]), str(payload.get("updated_running_summary", "")).strip())

    if authors_only:
        rss_path = None
        publish_result = {
            "mode": "spotify_authors",
            "synced": False,
            "note": "Updated local audiobook chapter/bundle. Upload the completed story manually in Spotify for Authors.",
        }
    else:
        rss_path = build_rss_feed(cfg, db)
        publish_result = sync_published_feed(cfg, new_audio_path=audio.audio_path)
        if publish_result.get("synced"):
            db.mark_episode_publish_status(episode_id, "rss_published")
    db.log_run(
        "regenerate_episode", "success",
        f"Regenerated '{story['title']}' episode {ep_num}; remote Spotify may retain its previous audio until re-ingested.",
        {"episode_id": episode_id, "audio_file": audio.audio_filename},
    )
    return {"episode_id": episode_id, "rss_path": str(rss_path) if rss_path else "", "publish": publish_result}


def publish_episode_now(cfg: StudioConfig, db: StudioDB, episode_id: int) -> dict[str, Any]:
    """Rebuild the feed and immediately sync an existing episode to its configured host."""
    if str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors":
        raise ValueError(
            "Audiobook-only mode does not publish individual chapters. "
            "Upload the completed story bundle in Spotify for Authors."
        )
    episode = db.get_episode(episode_id)
    if not episode:
        raise ValueError(f"Episode {episode_id} was not found.")

    filename = str(episode.get("audio_filename", ""))
    if not filename or Path(filename).name != filename:
        raise ValueError("Episode audio file is missing or has an invalid filename.")
    audio_path = (cfg.audio_dir / filename).resolve()
    if audio_path.parent != cfg.audio_dir.resolve() or not audio_path.is_file():
        raise ValueError("Episode audio file was not found in the configured audio folder.")

    rss_path = build_rss_feed(cfg, db)
    rss_check = validate_rss_feed(rss_path)
    if not rss_check.get("valid"):
        raise RuntimeError("RSS feed validation failed; episode was not synced.")

    publish_result = sync_published_feed(cfg, new_audio_path=audio_path)
    if publish_result.get("synced") and episode.get("publish_status") != "synced":
        db.mark_episode_publish_status(episode_id, "rss_published")
    db.log_run(
        "publish_episode", "success" if publish_result.get("synced") else "error",
        f"Manually synced '{episode['story_title']}' episode {episode['episode_number']} to the configured publishing target.",
        {"episode_id": episode_id, "publish": publish_result},
    )
    return {
        "episode_id": episode_id,
        "rss_path": str(rss_path),
        "rss_valid": True,
        "publish": publish_result,
        "spotify_upload": False,
    }
