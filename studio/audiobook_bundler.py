"""Packages completed 7-episode stories (English or Hindi) into Spotify for Authors bundles."""

from __future__ import annotations

import csv
import base64
import hashlib
import json
import os
import subprocess
import shutil
import ssl
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request
from xml.sax.saxutils import escape
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps
import certifi
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as PDFImage
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from studio.config import StudioConfig
from studio.db import StudioDB
from studio.llm import LLMClient
from studio.rss import generate_cover_svg


def _fallback_upload_metadata(cfg: StudioConfig, story: dict[str, Any], episodes: list[dict[str, Any]], taste: Any) -> dict[str, str]:
    is_hi = str(story.get("language", "en")).lower().startswith("hi")
    lang_label = "हिंदी" if is_hi else "English"
    title = str(story["title"]).strip()
    subtitle = f"{taste.name} — {lang_label} Audiobook"
    if is_hi:
        description = (
            f"{story.get('logline', '')} यह {len(episodes)} अध्यायों की संपूर्ण {taste.name} ऑडियोबुक है। "
            "इसका वर्णन डिजिटल आवाज़ में किया गया है।"
        )
    else:
        description = (
            f"{story.get('logline', '')} Set in {story.get('setting', '')}. "
            f"This complete {len(episodes)}-chapter {taste.name.lower()} audiobook is narrated using a digital voice."
        )
    scene_prompt = f"Literary audiobook cover for {title}; {taste.name}; {story.get('setting', '')}"
    return {
        "title": title,
        "subtitle": subtitle,
        "series_name": str(cfg.show.get("title_hi" if is_hi else "title", "Midnight Chapters")),
        "description": description[:1900],
        "cover_art_prompt": scene_prompt[:500],
        "metadata_source": "local_fallback",
    }


def generate_spotify_upload_metadata(
    cfg: StudioConfig, story: dict[str, Any], episodes: list[dict[str, Any]], taste: Any
) -> dict[str, Any]:
    """Use the configured LLM to prepare polished Spotify for Authors listing copy."""
    fallback = _fallback_upload_metadata(cfg, story, episodes, taste)
    client = LLMClient(cfg)
    if client.provider == "mock":
        return fallback

    lang = "Hindi" if str(story.get("language", "en")).lower().startswith("hi") else "English"
    chapter_summaries = [
        {"chapter": int(ep["episode_number"]), "title": str(ep["title"]), "summary": str(ep.get("summary", ""))}
        for ep in episodes
    ]
    system_prompt = (
        "You are a professional audiobook metadata editor. Return only valid JSON with keys "
        "subtitle, series_name, description, cover_art_prompt. Keep the supplied book title unchanged (the caller sets it). "
        "Write polished, accurate, spoiler-light, platform-ready copy in the book's language. "
        "Description must be plain text, under 1800 characters, with no HTML, markdown, invented claims, "
        "or contact details. The audiobook is digitally narrated; mention that clearly in the description. "
        "Use series_name_hint as the exact series name for consistency. The cover_art_prompt should describe "
        "a tasteful square literary cover illustration, without text or logos."
    )
    user_prompt = json.dumps(
        {
            "language": lang,
            "book_title": story["title"],
            "series_name_hint": fallback["series_name"],
            "genre": taste.name,
            "mood": taste.mood,
            "logline": story.get("logline", ""),
            "setting": story.get("setting", ""),
            "characters": story.get("characters", []),
            "chapter_summaries": chapter_summaries,
            "narration_disclosure": (
                str(cfg.show.get("digital_voice_notice_hi", "यह ऑडियोबुक डिजिटल आवाज़ द्वारा सुनाई गई है।"))
                if lang == "Hindi"
                else str(cfg.show.get("digital_voice_notice", "This audiobook is narrated by a digital voice."))
            ),
        },
        ensure_ascii=False,
    )
    try:
        generated = client.generate_json(system_prompt, user_prompt)
    except Exception:
        # A book bundle should still be created if the metadata API is temporarily unavailable.
        return fallback

    subtitle = str(generated.get("subtitle", fallback["subtitle"])).strip()[:200]
    description = str(generated.get("description", fallback["description"])).strip()
    cover_prompt = str(generated.get("cover_art_prompt", fallback["cover_art_prompt"])).strip()
    if not description:
        description = fallback["description"]
    if not cover_prompt:
        cover_prompt = fallback["cover_art_prompt"]
    is_hi = lang == "Hindi"
    disclosure = str(
        cfg.show.get("digital_voice_notice_hi", "यह ऑडियोबुक डिजिटल आवाज़ द्वारा सुनाई गई है।")
        if is_hi
        else cfg.show.get("digital_voice_notice", "This audiobook is narrated by a digital voice.")
    ).strip()
    if disclosure and disclosure.casefold() not in description.casefold():
        description = f"{description.rstrip()} {disclosure}".strip()
    return {
        "title": str(story["title"]).strip(),
        "subtitle": subtitle,
        "series_name": str(generated.get("series_name", fallback["series_name"])).strip()[:160] or fallback["series_name"],
        "description": description[:1900],
        "cover_art_prompt": cover_prompt[:500],
        "metadata_source": client.provider,
    }


def _font_path(is_hi: bool, bold: bool = False) -> str | None:
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
        if is_hi
        else [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        ]
    )
    return next((candidate for candidate in candidates if Path(candidate).exists()), None)


def _wrap_cover_title(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return [text]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _create_cover_jpeg(
    path: Path, *, title: str, subtitle: str, author: str, prompt: str, is_hi: bool,
    generated_art: bytes | None = None,
) -> None:
    """Save cover art with its title, subtitle, and author typeset at the bottom."""
    size = 3000
    if generated_art:
        with Image.open(BytesIO(generated_art)) as source:
            image = ImageOps.fit(source.convert("RGB"), (size, size), method=Image.Resampling.LANCZOS)
    else:
        seed = hashlib.sha256(prompt.encode("utf-8")).digest()
        colors_rgb = [
            (int(seed[0]) // 2, int(seed[1]) // 2, int(seed[2]) // 2),
            (max(12, int(seed[3]) // 2), max(12, int(seed[4]) // 2), max(12, int(seed[5]) // 2)),
        ]
        image = Image.new("RGB", (size, size))
        gradient_draw = ImageDraw.Draw(image)
        for y in range(size):
            t = y / (size - 1)
            color = tuple(int(colors_rgb[0][i] * (1 - t) + colors_rgb[1][i] * t) for i in range(3))
            gradient_draw.line((0, y, size, y), fill=color)
    draw = ImageDraw.Draw(image, "RGBA")
    panel_top = int(size * 0.70)
    draw.rounded_rectangle(
        (90, panel_top, size - 90, size - 55),
        radius=48,
        fill=(0, 0, 0, 118),
    )
    font_file = _font_path(is_hi)
    title_font_size = 220
    title_font = ImageFont.truetype(font_file, title_font_size) if font_file else ImageFont.load_default(size=title_font_size)
    title_lines = _wrap_cover_title(draw, title, title_font, size - 400)
    while max(draw.textbbox((0, 0), line, font=title_font)[2] for line in title_lines) > size - 400 and title_font_size > 100:
        title_font_size -= 10
        title_font = ImageFont.truetype(font_file, title_font_size) if font_file else ImageFont.load_default(size=title_font_size)
        title_lines = _wrap_cover_title(draw, title, title_font, size - 400)
    line_height = int(title_font_size * 1.2)
    title_y = size - 390 - line_height * len(title_lines)
    for line in title_lines:
        draw.text(
            (size // 2, title_y), line, font=title_font, anchor="mt", fill=(255, 255, 255, 255),
            stroke_width=4, stroke_fill=(0, 0, 0, 190),
        )
        title_y += line_height
    detail_font_size = 92
    detail_font_file = _font_path(is_hi, bold=False)
    detail_font = ImageFont.truetype(detail_font_file, detail_font_size) if detail_font_file else ImageFont.load_default(size=detail_font_size)
    draw.text(
        (size // 2, size - 255), subtitle[:95], font=detail_font, anchor="mm",
        fill=(232, 239, 248, 255), stroke_width=2, stroke_fill=(0, 0, 0, 175),
    )
    draw.text(
        (size // 2, size - 125), author[:90], font=detail_font, anchor="mm",
        fill=(188, 198, 215, 255), stroke_width=2, stroke_fill=(0, 0, 0, 175),
    )
    image.save(path, format="JPEG", quality=94, optimize=True, progressive=True)


def _english_visual_direction(prompt: str) -> str:
    """Keep visual guidance from nudging image models to reproduce titles or scripts."""
    parts = [part.strip() for part in str(prompt).split(";") if part.strip()]
    if parts and "cover for" in parts[0].casefold():
        parts = parts[1:]
    visual_direction = " ".join(parts).encode("ascii", errors="ignore").decode("ascii")
    return visual_direction[:400] or "a vivid, cinematic literary scene with a clear focal subject"


def _generate_openai_cover_art(prompt: str) -> tuple[bytes | None, str, str]:
    """Request original square audiobook cover illustration from OpenAI GPT Image."""
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None, "local_artwork_fallback", "OPENAI_API_KEY is not configured; add it in Settings & Spotify to generate the cover with GPT Image."
    visual_direction = _english_visual_direction(prompt)
    final_prompt = (
        "Create only a premium, full-bleed square literary audiobook illustration. This is image-only artwork. "
        f"Visual direction: {visual_direction}. Make the artwork vivid, colourful, eye-catching, and emotionally inviting, "
        "with rich harmonious colours, strong contrast, a clear focal subject, and refined cinematic lighting. "
        "Use an asymmetrical scene made from natural, irregular forms, with the subject clearly visible. "
        "Do not turn the scene into a poster, logo, diagram, or graphic design. "
        "Do not render any text, writing, lettering, symbols, signage, labels, title, or author anywhere. "
        "Keep the top quarter as clean, uninterrupted atmospheric background. "
        "Create polished, professional bookstore-quality art that remains clear at thumbnail size."
    )
    payload = {
        "model": "gpt-image-2.5-sunburst",
        "prompt": final_prompt,
        "size": "1024x1024",
        "quality": "high",
        "output_format": "jpeg",
        "n": 1,
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/images/generations",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(request, timeout=300, context=ssl_context) as response:
            result = json.loads(response.read().decode("utf-8"))
        image_b64 = (result.get("data") or [{}])[0].get("b64_json", "")
        if image_b64:
            return base64.b64decode(image_b64), "openai-gpt-image-2.5-sunburst", ""
        return None, "local_artwork_fallback", "OpenAI returned no image; using the local cover fallback."
    except urllib.error.HTTPError as exc:
        try:
            details = json.loads(exc.read().decode("utf-8", errors="replace"))
            message = str(details.get("error", {}).get("message", ""))
        except (json.JSONDecodeError, AttributeError):
            message = ""
        if exc.code == 429 or "quota" in message.lower() or "billing" in message.lower():
            return (
                None,
                "local_artwork_fallback",
                "GPT Image generation is unavailable for this API account (quota/billing limit). "
                "Check OpenAI API billing and project limits, then retry Prepare Upload Package. "
                + (message[:350] if message else ""),
            )
        if exc.code in (401, 403):
            return None, "local_artwork_fallback", "OpenAI rejected the API key or image-model access; check OPENAI_API_KEY and project access."
        return None, "local_artwork_fallback", f"GPT Image returned HTTP {exc.code}; using the local cover fallback."
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        return None, "local_artwork_fallback", f"Could not connect to OpenAI for GPT Image generation ({type(reason).__name__}: {reason}); using the local cover fallback."
    except Exception as exc:
        return None, "local_artwork_fallback", f"GPT Image generation failed ({type(exc).__name__}); using the local cover fallback."


def _generate_cloudflare_cover_art(prompt: str) -> tuple[bytes | None, str, str]:
    """Generate cover illustration with Cloudflare Workers AI FLUX.1 schnell."""
    account_id = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account_id or not api_token:
        return (
            None,
            "local_artwork_fallback",
            "Cloudflare Workers AI is not configured; add CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in Settings.",
        )
    visual_direction = _english_visual_direction(prompt)
    final_prompt = (
        "Premium full-bleed square literary audiobook illustration. This is image-only artwork. "
        f"Visual direction: {visual_direction}. Make the artwork vivid, colourful, eye-catching, and emotionally inviting, "
        "with rich harmonious colours, strong contrast, a clear focal subject, and refined cinematic lighting. "
        "Use an asymmetrical scene made from natural, irregular forms, with the subject clearly visible. "
        "Do not turn the scene into a poster, logo, diagram, or graphic design. "
        "Do not render any text, writing, lettering, symbols, signage, labels, title, or author anywhere. "
        "Keep the top quarter as clean, uninterrupted atmospheric background. "
        "Create polished, professional bookstore-quality art that remains clear at thumbnail size."
    )
    request = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell",
        data=json.dumps({"prompt": final_prompt, "steps": 4}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_token}"},
        method="POST",
    )
    try:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(request, timeout=300, context=ssl_context) as response:
            content_type = response.headers.get("Content-Type", "")
            response_bytes = response.read()
        if content_type.startswith("image/"):
            return response_bytes, "cloudflare-flux-1-schnell", ""
        result = json.loads(response_bytes.decode("utf-8"))
        image_b64 = str((result.get("result") or {}).get("image", ""))
        if image_b64:
            return base64.b64decode(image_b64), "cloudflare-flux-1-schnell", ""
        errors = result.get("errors") or []
        message = "; ".join(str(error.get("message", error)) for error in errors)
        return None, "local_artwork_fallback", "Cloudflare Workers AI returned no image" + (f": {message}" if message else "; using the local cover fallback.")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
            details = "; ".join(str(error.get("message", error)) for error in payload.get("errors", []))
        except (json.JSONDecodeError, AttributeError):
            details = ""
        return None, "local_artwork_fallback", f"Cloudflare Workers AI returned HTTP {exc.code}" + (f": {details}" if details else "; using the local cover fallback.")
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        return None, "local_artwork_fallback", f"Could not connect to Cloudflare Workers AI ({type(reason).__name__}: {reason}); using the local cover fallback."
    except Exception as exc:
        return None, "local_artwork_fallback", f"Cloudflare image generation failed ({type(exc).__name__}); using the local cover fallback."


def _generate_cover_art(prompt: str, provider: str) -> tuple[bytes | None, str, str]:
    provider = provider.strip().lower()
    if provider == "openai":
        return _generate_openai_cover_art(prompt)
    return _generate_cloudflare_cover_art(prompt)


def _create_supplemental_pdf(
    path: Path, *, metadata: dict[str, Any], chapters: list[dict[str, Any]], author: str,
    cover_path: Path | None = None,
) -> None:
    """Create a Unicode/shaping-aware chapter guide with the cover and summaries."""
    document = SimpleDocTemplate(
        str(path), pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=20 * mm, bottomMargin=20 * mm, title=metadata["title"], author=author,
    )
    is_hi = str(metadata.get("language", "en")).lower().startswith("hi")
    font_name = _register_pdf_font(is_hi)
    styles = getSampleStyleSheet()
    shaping = bool(is_hi)
    title_style = ParagraphStyle(
        "BookTitleUnicode", parent=styles["Title"], fontName=font_name, shaping=shaping,
        alignment=TA_CENTER, textColor=colors.HexColor("#17324d"), fontSize=24, leading=33,
        spaceAfter=9 * mm,
    )
    subtitle_style = ParagraphStyle(
        "BookSubUnicode", parent=styles["Normal"], fontName=font_name, shaping=shaping,
        alignment=TA_CENTER, textColor=colors.HexColor("#4d6b87"), fontSize=12, leading=19,
    )
    chapter_style = ParagraphStyle(
        "ChapterHeadUnicode", parent=styles["Heading2"], fontName=font_name, shaping=shaping,
        textColor=colors.HexColor("#17324d"), fontSize=15, leading=22, spaceBefore=10, spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "BookBodyUnicode", parent=styles["BodyText"], fontName=font_name, shaping=shaping,
        alignment=TA_LEFT, fontSize=10.5, leading=17, spaceAfter=8,
    )
    section_style = ParagraphStyle(
        "SectionUnicode", parent=styles["Heading1"], fontName=font_name, shaping=shaping,
        textColor=colors.HexColor("#17324d"), fontSize=19, leading=25, spaceBefore=8, spaceAfter=10,
    )
    story_flow: list[Any] = []
    if cover_path and cover_path.is_file():
        cover = PDFImage(str(cover_path), width=92 * mm, height=92 * mm, kind="proportional")
        cover.hAlign = "CENTER"
        story_flow.extend([Spacer(1, 8 * mm), cover, Spacer(1, 9 * mm)])
    story_flow.extend([
        Paragraph(escape(metadata["title"]), title_style),
        Paragraph(escape(metadata.get("subtitle", "")), subtitle_style),
        Spacer(1, 4 * mm),
        Paragraph(f"By {escape(author)}", subtitle_style),
        Spacer(1, 8 * mm),
        Paragraph(escape(metadata.get("description", "")), body_style),
        Spacer(1, 4 * mm),
        Paragraph("अध्याय मार्गदर्शिका" if is_hi else "Chapter Guide", section_style),
    ])
    for chapter in chapters:
        story_flow.append(Paragraph(escape(str(chapter["title"])), chapter_style))
        story_flow.append(Paragraph(escape(str(chapter.get("summary", ""))), body_style))
    document.build(story_flow)


def _register_pdf_font(is_hi: bool) -> str:
    """Register a real Unicode font and enable HarfBuzz shaping for Indic scripts."""
    if is_hi:
        candidates = [
            ("/System/Library/Fonts/Supplemental/Devanagari Sangam MN.ttc", 0),
            ("/System/Library/Fonts/Supplemental/DevanagariMT.ttc", 0),
            ("/System/Library/Fonts/Supplemental/ITFDevanagari.ttc", 0),
        ]
        font_name = "SpotifyDevanagari"
    else:
        candidates = [
            ("/System/Library/Fonts/Supplemental/Arial.ttf", 0),
            ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
        ]
        font_name = "SpotifyLatin"

    if font_name in pdfmetrics.getRegisteredFontNames():
        return font_name
    font_path, subfont_index = next(
        ((Path(path), index) for path, index in candidates if Path(path).is_file()),
        (None, 0),
    )
    if font_path is None:
        raise RuntimeError(f"No Unicode {'Devanagari' if is_hi else 'Latin'} font was found for supplemental PDF export.")
    pdfmetrics.registerFont(TTFont(font_name, str(font_path), subfontIndex=subfont_index, shapable=is_hi))
    return font_name


def _copy_spotify_compatible_audio(source: Path, chapters_dir: Path, chapter_number: int) -> tuple[str, str]:
    """Copy supported audio as-is, or convert macOS M4A narration to Spotify-supported WAV."""
    supported = {".mp3", ".wav", ".flac"}
    suffix = source.suffix.lower()
    if suffix in supported:
        filename = f"chapter_{chapter_number:02d}{suffix}"
        shutil.copy2(source, chapters_dir / filename)
        return filename, ""

    afconvert = shutil.which("afconvert")
    if suffix in {".m4a", ".aac", ".mp4"} and afconvert:
        filename = f"chapter_{chapter_number:02d}.wav"
        target = chapters_dir / filename
        subprocess.run(
            [afconvert, "-f", "WAVE", "-d", "LEI16", str(source), str(target)],
            check=True,
            capture_output=True,
            text=True,
        )
        if target.is_file() and target.stat().st_size:
            return filename, ""
        raise RuntimeError(f"Audio conversion produced no output for chapter {chapter_number}.")

    filename = f"chapter_{chapter_number:02d}{source.suffix or '.audio'}"
    shutil.copy2(source, chapters_dir / filename)
    return filename, f"Chapter {chapter_number} audio remains {source.suffix or 'unknown'}; Spotify recommends MP3, WAV, or FLAC."


def bundle_story_as_audiobook(
    cfg: StudioConfig,
    db: StudioDB,
    story_id: int,
    *,
    force_cover_art: bool = False,
    existing_upload_metadata: dict[str, Any] | None = None,
) -> Path:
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
    # Re-bundling may change chapter formats (for example M4A -> WAV). Remove
    # prior generated chapter files so stale formats do not create duplicate uploads.
    for stale_chapter in chapters_dir.glob("chapter_*"):
        if stale_chapter.is_file():
            stale_chapter.unlink()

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
    audio_warnings: list[str] = []
    total_duration = 0
    total_words = 0

    for ep in episodes:
        ep_num = int(ep["episode_number"])
        src_audio = cfg.audio_dir / ep["audio_filename"]
        ext = src_audio.suffix or ".m4a"
        if src_audio.exists():
            chapter_filename, audio_warning = _copy_spotify_compatible_audio(src_audio, chapters_dir, ep_num)
            if audio_warning:
                audio_warnings.append(audio_warning)
        else:
            chapter_filename = f"chapter_{ep_num:02d}{ext}"
            audio_warnings.append(f"Chapter {ep_num} audio source was missing during bundling.")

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
    upload_metadata = existing_upload_metadata or generate_spotify_upload_metadata(cfg, story, episodes, taste)
    cover_jpeg = bundle_dir / "cover.jpg"
    cover_image_source = ""
    cover_image_error = ""
    generated_art: bytes | None = None
    previous_metadata: dict[str, Any] = {}
    if cover_jpeg.is_file() and not force_cover_art:
        try:
            previous_metadata = json.loads((bundle_dir / "metadata.json").read_text(encoding="utf-8"))
            cover_image_source = str(previous_metadata.get("cover_image_source", ""))
            cover_image_error = str(previous_metadata.get("cover_image_error", ""))
        except (OSError, json.JSONDecodeError):
            pass
    if force_cover_art or not cover_image_source:
        generated_art, cover_image_source, cover_image_error = _generate_cover_art(
            str(upload_metadata["cover_art_prompt"]), str(cfg.raw.get("images", {}).get("provider", "cloudflare"))
        )
        _create_cover_jpeg(
            cover_jpeg,
            title=str(upload_metadata["title"]),
            subtitle=str(upload_metadata["subtitle"] or taste.name),
            author=str(cfg.show.get("author", "Creator")),
            prompt=str(upload_metadata["cover_art_prompt"]),
            is_hi=is_hi,
            generated_art=generated_art,
        )
    else:
        cover_image_source = str(previous_metadata.get("cover_image_source", "local_artwork_fallback"))
    metadata = {
        "title": upload_metadata["title"],
        "subtitle": upload_metadata["subtitle"],
        "series_name": upload_metadata["series_name"],
        "series_number": int(story.get("season_number", 1)),
        "description": upload_metadata["description"],
        "cover_art_prompt": upload_metadata["cover_art_prompt"],
        "cover_image_source": cover_image_source,
        "cover_image_error": cover_image_error,
        "metadata_source": upload_metadata["metadata_source"],
        "cover_image": cover_jpeg.name,
        "language": "hi-IN" if is_hi else "en-US",
        "author": str(cfg.show.get("author", "Creator")),
        "narrator": f"Digital Voice ({episodes[0].get('tts_provider', 'tts')} / {episodes[0].get('voice_used', '')})",
        "digital_voice_narration": True,
        "spotify_disclosure_required": True,
        "disclosure_text": disclosure_notice,
        "genre": story["taste_name"],
        "mood": taste.mood,
        "setting": story["setting"],
        "characters": story["characters"],
        "total_chapters": len(episodes),
        "total_words": total_words,
        "total_duration_seconds": total_duration,
        "total_duration_minutes": round(total_duration / 60.0, 1),
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "chapters": chapters_meta,
        "audio_warnings": audio_warnings,
    }
    (bundle_dir / "metadata.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")

    supplemental_pdf = bundle_dir / "supplemental.pdf"
    _create_supplemental_pdf(
        supplemental_pdf,
        metadata=metadata,
        chapters=chapters_meta,
        author=str(cfg.show.get("author", "Creator")),
        cover_path=cover_jpeg,
    )

    cover_source_note = (
        "AI-generated illustration with the book title, subtitle, and author typeset at the bottom."
        if cover_image_source in ("openai-gpt-image-2.5-sunburst", "cloudflare-flux-1-schnell")
        else cover_image_error or "Locally rendered fallback cover. Configure the selected image provider, then retry cover generation."
    )
    checklist = f"""# Spotify for Authors Upload Package: {story['title']}

- **Language:** {lang_label}
- **Genre / Mood:** {story['taste_name']} — {taste.mood}
- **Chapters:** {len(episodes)} audio chapters ({metadata['total_duration_minutes']} min total)
- **Title:** {metadata['title']}
- **Subtitle:** {metadata['subtitle']}
- **Series:** {metadata['series_name']} — #{metadata['series_number']}
- **Description:** {metadata['description']}
- **Cover Art:** Upload `cover.jpg` (square 3000×3000 JPEG). {cover_source_note}
- **Supplemental PDF:** `supplemental.pdf` is an optional chapter guide.
- **Audio files:** Chapters are bundled as MP3/WAV/FLAC where available; M4A is converted to WAV on macOS. Check `metadata.json` for any conversion warnings.
- **Mandatory Disclosure:** Check **"This audiobook uses digital voice narration"** on https://authors.spotify.com.
- **Metadata & Manuscript:** `metadata.json`, `chapters.csv`, and `manuscript.txt`.
"""
    (bundle_dir / "README_SPOTIFY_FOR_AUTHORS.md").write_text(checklist, encoding="utf-8")
    db.set_story_bundle_path(story_id, str(bundle_dir))
    return bundle_dir
