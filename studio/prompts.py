"""Prompt builders for bilingual (English & Hindi) serialized 7-episode audiobook arcs."""

from __future__ import annotations

from typing import Any

from studio.config import TasteProfile


def _language_instruction(language: str) -> str:
    if (language or "en").lower().startswith("hi"):
        return (
            "OUTPUT LANGUAGE: Natural, vivid, idiomatic spoken HINDI written in Devanagari script (हिंदी). "
            "Write title, logline, setting, characters, arc_outline, summary, recap_from_previous, ending_hook, "
            "and script_text entirely in fluent Hindi suited for Indian audiobook listeners — "
            "avoid stiff literal English translations."
        )
    return (
        "OUTPUT LANGUAGE: Natural, vivid, evocative spoken ENGLISH suited for audiobook listening."
    )


def build_series_bible_prompt(
    *,
    taste: TasteProfile,
    language: str = "en",
    total_episodes: int,
    audience: str,
    avoid_titles: list[str],
    queued_idea: dict[str, Any] | None = None,
) -> tuple[str, str]:
    lang_note = _language_instruction(language)
    system_prompt = (
        "You are an acclaimed showrunner and audiobook novelist creating tightly plotted, "
        "bingeable serialized fiction designed for audio listening. "
        "Respond strictly with valid JSON (no markdown fences, no extra commentary)."
    )

    idea_block = ""
    if queued_idea:
        idea_block = (
            f"\nUSER-REQUESTED STORY SEED (build the series around this):\n"
            f"- Title hint: {queued_idea['title']}\n"
            f"- Premise hint: {queued_idea['premise']}\n"
        )

    avoid_block = ""
    if avoid_titles:
        avoid_block = f"\nDo NOT reuse or closely echo these past titles: {', '.join(avoid_titles[:15])}\n"

    themes = ", ".join(taste.themes) if taste.themes else "original evocative motifs"

    user_prompt = f"""Create a complete {total_episodes}-episode serialized audiobook Series Bible.

{lang_note}
TARGET TASTE / GENRE: {taste.name}
MOOD & TONE: {taste.mood}
SUGGESTED THEMES: {themes}
AUDIENCE: {audience}
{idea_block}{avoid_block}
Requirements:
1. Title must be evocative, memorable, original, and fit Spotify audiobook discovery.
2. Design a tightly connected {total_episodes}-episode story arc where every episode flows directly into the next, escalating tension and emotional stakes, and Episode {total_episodes} completely resolves the central mystery/conflict with a satisfying finale.
3. Keep the cast compact (3 to 4 memorable characters) with distinct speech rhythms suited for single-narrator audio.

Return ONLY a JSON object with this exact schema:
{{
  "title": "Story Title",
  "logline": "One compelling 1-2 sentence hook for the series.",
  "setting": "Vivid description of the primary world/location.",
  "characters": [
    {{"name": "Character Name", "role": "Role", "trait": "Memorable trait or motivation"}}
  ],
  "arc_outline": [
    "Episode 1: ...",
    "Episode 2: ...",
    "... one crisp beat per episode up to Episode {total_episodes} (Finale) ..."
  ]
}}"""
    return system_prompt, user_prompt


def build_episode_prompt(
    *,
    story: dict[str, Any],
    taste: TasteProfile,
    language: str = "en",
    episode_number: int,
    total_episodes: int,
    previous_episode: dict[str, Any] | None,
    target_words: int,
    include_recap: bool,
    include_next_hook: bool,
) -> tuple[str, str]:
    is_first = episode_number == 1
    is_finale = episode_number >= total_episodes
    lang_note = _language_instruction(language)

    system_prompt = (
        "You are an expert audiobook author writing spoken-word narration meant to be read aloud "
        "by a single narrator. Use natural cadence, sensory detail, vivid dialogue, clear scene "
        "transitions, and avoid markdown formatting, stage directions, or sound-effect brackets. "
        "Respond strictly with valid JSON (no markdown fences)."
    )

    outline = story.get("arc_outline", [])
    current_beat = outline[episode_number - 1] if episode_number - 1 < len(outline) else f"Episode {episode_number} progression"
    next_beat = outline[episode_number] if episode_number < len(outline) else "Satisfying finale resolution"

    chars = "\n".join(
        f"- {c.get('name', 'Character')} ({c.get('role', '')}): {c.get('trait', '')}"
        for c in story.get("characters", [])
    )

    if is_first:
        continuity_block = (
            "This is EPISODE 1 (SERIES PREMIERE). Open immediately with an intriguing audio hook "
            "that drops the listener into the world, introduces the protagonist and central inciting event, "
            "and leaves an unmistakable unanswered question."
        )
    else:
        prev_hook = previous_episode.get("ending_hook", "") if previous_episode else ""
        prev_title = previous_episode.get("title", "") if previous_episode else ""
        prev_summary = previous_episode.get("summary", "") if previous_episode else ""
        prev_tail = ""
        if previous_episode and previous_episode.get("script_text"):
            words = previous_episode["script_text"].split()
            prev_tail = " ".join(words[-140:])
        continuity_block = f"""CONTINUITY FROM PREVIOUS EPISODE (Episode {episode_number - 1}: "{prev_title}"):
- Running story summary so far: {story.get('running_summary', '')}
- Episode {episode_number - 1} summary: {prev_summary}
- Ending cliffhanger / hook to pick up immediately: {prev_hook}
- Final lines of Episode {episode_number - 1}: "{prev_tail}"

You MUST open seamlessly from Episode {episode_number - 1}'s ending ({"include a crisp 2-sentence 'Previously on / पिछली कड़ी में' spoken bridge before diving straight back into the scene" if include_recap else "resume directly inside the unresolved moment"})."""

    if is_finale:
        ending_block = (
            f"This is EPISODE {episode_number} OF {total_episodes} — THE GRAND FINALE.\n"
            "Resolve ALL central conflicts and character arcs decisively. Deliver an emotionally resonant closing scene, "
            "then end the narration with a warm brief sign-off thanking the listener for finishing the story "
            "and teasing that a brand-new 7-episode story begins tomorrow."
        )
    else:
        ending_block = (
            f"Build toward the upcoming beat ({next_beat}). "
            + (
                "End on a compelling cliffhanger or revelation that directly pulls the listener into tomorrow's episode, "
                "followed by one natural closing line teasing tomorrow's continuation."
                if include_next_hook
                else "End with forward momentum."
            )
        )

    user_prompt = f"""Write Episode {episode_number} of {total_episodes} for the serialized audiobook "{story['title']}".

{lang_note}
GENRE / TASTE: {taste.name} ({taste.mood})
LOGLINE: {story['logline']}
SETTING: {story['setting']}
CHARACTERS:
{chars}

FULL ARC OUTLINE:
{chr(10).join(outline)}

TODAY'S BEAT (Episode {episode_number}): {current_beat}

{continuity_block}

ENDING INSTRUCTION:
{ending_block}

TARGET LENGTH: approximately {target_words} spoken words. Write rich, immersive prose with crisp paragraph breaks ready for TTS narration. No markdown symbols (*, #, _), no [SFX], no speaker labels like "NARRATOR:".

Return ONLY a JSON object with this exact schema:
{{
  "episode_title": "Short evocative episode title (without 'Episode X:' prefix)",
  "summary": "2-3 sentence listener-facing description of this episode (avoid spoiling the ending twist).",
  "recap_from_previous": "1-2 sentence spoken recap bridging from previous episode (empty string for Episode 1).",
  "ending_hook": "1-2 sentence note describing the exact final moment / cliffhanger (or final resolution for finale) for continuity into the next episode.",
  "updated_running_summary": "Updated concise 3-5 sentence cumulative summary of the entire story THROUGH the end of Episode {episode_number}.",
  "script_text": "Full spoken-word narration script ready for text-to-speech."
}}"""
    return system_prompt, user_prompt
