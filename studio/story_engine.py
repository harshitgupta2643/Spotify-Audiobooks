"""Bilingual daily serialized story continuity engine (English & Hindi 7-episode arcs)."""

from __future__ import annotations

import re
from typing import Any

from studio.config import StudioConfig, TasteProfile
from studio.db import StudioDB
from studio.llm import LLMClient, mock_episode, mock_series_bible
from studio.prompts import build_episode_prompt, build_series_bible_prompt
from studio.tastes import select_next_taste


def slugify(text: str, fallback: str = "story") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:55] or fallback


class StoryEngine:
    def __init__(self, cfg: StudioConfig, db: StudioDB):
        self.cfg = cfg
        self.db = db
        self.llm = LLMClient(cfg)

    def ensure_active_story(
        self, *, language: str = "en", preferred_taste_id: str | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Return (active_story_for_language, created_new)."""
        active = self.db.get_active_story(language=language)
        if active is not None:
            return active, False

        queued = self.db.pop_next_queued_idea(language=language)
        taste_hint = preferred_taste_id or (queued["taste_id"] if queued else None)
        taste = select_next_taste(
            self.cfg, self.db, preferred_taste_id=taste_hint, language=language
        )

        total_eps = self.cfg.episodes_per_story
        avoid_titles = self.db.recent_story_titles(limit=20)
        story_index = self.db.count_stories(language=language)
        season_number = story_index + 1

        if self.llm.provider == "mock":
            bible = mock_series_bible(
                taste=taste,
                language=language,
                total_episodes=total_eps,
                avoid_titles=avoid_titles,
                queued_idea=queued,
                story_index=story_index,
            )
        else:
            sys_prompt, user_prompt = build_series_bible_prompt(
                taste=taste,
                language=language,
                total_episodes=total_eps,
                audience=str(self.cfg.story.get("audience", "General fiction listeners")),
                avoid_titles=avoid_titles,
                queued_idea=queued,
            )
            bible = self.llm.generate_json(sys_prompt, user_prompt)

        title = str(bible.get("title", f"Story {season_number}")).strip()
        slug = f"{language}-s{season_number:03d}-{slugify(title, fallback=f'{taste.id}-{season_number}')}"
        arc_outline = [str(item) for item in bible.get("arc_outline", [])]
        while len(arc_outline) < total_eps:
            arc_outline.append(f"Episode {len(arc_outline) + 1}: Story progression toward finale.")

        story = self.db.create_story(
            slug=slug,
            title=title,
            language=language,
            taste_id=taste.id,
            taste_name=taste.name,
            logline=str(bible.get("logline", "")).strip(),
            setting=str(bible.get("setting", "")).strip(),
            characters=list(bible.get("characters", [])),
            arc_outline=arc_outline[:total_eps],
            total_episodes=total_eps,
            season_number=season_number,
        )
        return story, True

    def generate_next_episode_script(
        self, story: dict[str, Any]
    ) -> tuple[dict[str, Any], int, bool, TasteProfile]:
        last_ep = self.db.get_last_episode_for_story(story["id"])
        ep_num = (int(last_ep["episode_number"]) + 1) if last_ep else 1
        return self.generate_episode_script(story, ep_num, previous_episode=last_ep)

    def generate_episode_script(
        self,
        story: dict[str, Any],
        episode_number: int,
        *,
        previous_episode: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], int, bool, TasteProfile]:
        """Generate script content for a specific episode number."""
        ep_num = int(episode_number)
        total_eps = int(story["total_episodes"])
        is_finale = ep_num >= total_eps
        language = str(story.get("language", "en"))
        taste = self.cfg.taste_by_id(story["taste_id"])

        if self.llm.provider == "mock":
            payload = mock_episode(
                story=story,
                taste=taste,
                language=language,
                episode_number=ep_num,
                total_episodes=total_eps,
                previous_episode=previous_episode,
            )
        else:
            sys_prompt, user_prompt = build_episode_prompt(
                story=story,
                taste=taste,
                language=language,
                episode_number=ep_num,
                total_episodes=total_eps,
                previous_episode=previous_episode,
                target_words=int(self.cfg.story.get("target_words_per_episode", 750)),
                include_recap=bool(self.cfg.story.get("include_recap", True)),
                include_next_hook=bool(self.cfg.story.get("include_next_hook", True)),
            )
            payload = self.llm.generate_json(sys_prompt, user_prompt)

        script_text = str(payload.get("script_text", "")).strip()
        if not script_text:
            raise RuntimeError("Story generator returned an empty script_text.")

        return payload, ep_num, is_finale, taste
