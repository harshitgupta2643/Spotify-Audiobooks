"""Packages completed 7-episode stories (English or Hindi) into Spotify for Authors bundles."""

from __future__ import annotations

import csv
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio.config import StudioConfig
from studio.db import StudioDB
from studio.rss import generate_cover_svg


def bundle_story_as_audiobook(cfg: StudioConfig, db: StudioDB, story_id: int) -> Path:
    story = db.get_story(story_id)
    if not story:
        raise ValueError(f"Story {story_id} not found")
    episodes = db.list_episodes(story_id=story_id)
    if not episodes:
        raise ValueError(f"Story {story_id} has no episodes to bundle")

    lang = str(story.get("language", "en")).lower()
    is_hi = lang.startswith("hi")
    taste = cfg.taste_by_id(story["taste_id"])
    bundle_dir = cfg.audiobooks_dir / story["slug"]
    chapters_dir = bundle_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    lang_label = "Hindi (हिन्दी)" if is_hi else "English"
    manuscript_parts = [
        f"{story['title']}",
        f"Language: {lang_label} | Genre: {story['taste_name']}",
        f"Author: {cfg.show.get('author', 'Creator')}",
        "",
        story["logline"],
        "=" * 60,
        "",
    ]
    chapters_meta: list[dict[str, Any]] = []
    total_duration = 0
    total_words = 0

    for ep in episodes:
        ep_num = int(ep["episode_number"])
        src_audio = cfg.audio_dir / ep["audio_filename"]
        ext = src_audio.suffix or ".m4a"
        chapter_filename = f"chapter_{ep_num:02d}{ext}"
        if src_audio.exists():
            shutil.copy2(src_audio, chapters_dir / chapter_filename)

        duration = int(ep.get("duration_seconds", 0))
        words = int(ep.get("word_count", 0))
        total_duration += duration
        total_words += words

        chapters_meta.append(
            {
                "chapter_number": ep_num,
                "title": f"{'अध्याय' if is_hi else 'Chapter'} {ep_num}: {ep['title']}",
                "filename": f"chapters/{chapter_filename}",
                "duration_seconds": duration,
                "word_count": words,
                "summary": ep["summary"],
            }
        )
        manuscript_parts.append(f"{'अध्याय' if is_hi else 'CHAPTER'} {ep_num}: {ep['title']}")
        manuscript_parts.append("-" * 40)
        manuscript_parts.append(ep["script_text"])
        manuscript_parts.append("\n")

    (bundle_dir / "manuscript.txt").write_text("\n".join(manuscript_parts), encoding="utf-8")

    with (bundle_dir / "chapters.csv").open("w", newline="", encoding="utf-8") as cf:
        writer = csv.DictWriter(
            cf, fieldnames=["chapter_number", "title", "filename", "duration_seconds", "word_count", "summary"]
        )
        writer.writeheader()
        writer.writerows(chapters_meta)

    (bundle_dir / "cover.svg").write_text(
        generate_cover_svg(
            story["title"],
            f"{lang_label} • {story['taste_name']} • {len(episodes)} Chapters",
            taste.accent_color,
        ),
        encoding="utf-8",
    )

    disclosure_notice = (
        str(cfg.show.get("digital_voice_notice_hi", "यह ऑडियोबुक डिजिटल आवाज़ द्वारा सुनाई गई है।"))
        if is_hi
        else str(cfg.show.get("digital_voice_notice", "This audiobook is narrated by a digital voice."))
    )
    metadata = {
        "title": story["title"],
        "subtitle": f"{lang_label} — {len(episodes)}-Chapter {story['taste_name']} Audiobook",
        "language": "hi-IN" if is_hi else "en-US",
        "author": str(cfg.show.get("author", "Creator")),
        "narrator": f"Digital Voice ({episodes[0].get('tts_provider', 'tts')} / {episodes[0].get('voice_used', '')})",
        "digital_voice_narration": True,
        "spotify_disclosure_required": True,
        "disclosure_text": disclosure_notice,
        "genre": story["taste_name"],
        "mood": taste.mood,
        "description": f"{disclosure_notice} {story['logline']}",
        "setting": story["setting"],
        "characters": story["characters"],
        "total_chapters": len(episodes),
        "total_words": total_words,
        "total_duration_seconds": total_duration,
        "total_duration_minutes": round(total_duration / 60.0, 1),
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "chapters": chapters_meta,
    }
    (bundle_dir / "metadata.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")

    checklist = f"""# Spotify for Authors Upload Package: {story['title']}

- **Language:** {lang_label}
- **Genre / Mood:** {story['taste_name']} — {taste.mood}
- **Chapters:** {len(episodes)} audio chapters ({metadata['total_duration_minutes']} min total)
- **Cover Art:** Convert `cover.svg` to a square `3000x3000` JPG/PNG before upload.
- **Mandatory Disclosure:** Check **"This audiobook uses digital voice narration"** on https://authors.spotify.com.
- **Metadata & Manuscript:** `metadata.json`, `chapters.csv`, and `manuscript.txt`.
"""
    (bundle_dir / "README_SPOTIFY_FOR_AUTHORS.md").write_text(checklist, encoding="utf-8")
    db.set_story_bundle_path(story_id, str(bundle_dir))
    return bundle_dir
