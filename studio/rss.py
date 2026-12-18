"""Spotify & iTunes-compliant RSS 2.0 feed generator (Combined, English, and Hindi feeds)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from studio.config import StudioConfig
from studio.db import StudioDB

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
ATOM_NS = "http://www.w3.org/2005/Atom"
SPOTIFY_NS = "http://www.spotify.com/ns/rss"


def _rfc2822(iso_ts: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except Exception:
        dt = datetime.now(timezone.utc)
    return format_datetime(dt)


def _format_duration(seconds: int) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def generate_cover_svg(title: str, subtitle: str, accent: str = "#38bdf8") -> str:
    safe_title = escape(title[:48])
    safe_sub = escape(subtitle[:72])
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1400" height="1400" viewBox="0 0 1400 1400">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0b1020"/>
      <stop offset="55%" stop-color="#131c38"/>
      <stop offset="100%" stop-color="#1e1633"/>
    </linearGradient>
    <radialGradient id="glow" cx="72%" cy="28%" r="45%">
      <stop offset="0%" stop-color="{accent}" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="{accent}" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="1400" height="1400" fill="url(#bg)"/>
  <rect width="1400" height="1400" fill="url(#glow)"/>
  <circle cx="1010" cy="390" r="240" fill="none" stroke="{accent}" stop-opacity="0.35" stroke-width="6"/>
  <circle cx="1010" cy="390" r="150" fill="none" stroke="{accent}" stop-opacity="0.55" stroke-width="4"/>
  <rect x="110" y="130" width="220" height="12" rx="6" fill="{accent}"/>
  <text x="110" y="235" fill="#cbd5e1" font-family="Helvetica, Arial, sans-serif" font-size="38" letter-spacing="6">DAILY AUDIOBOOK SERIES</text>
  <text x="110" y="760" fill="#f8fafc" font-family="Georgia, serif" font-weight="bold" font-size="78">{safe_title}</text>
  <text x="110" y="860" fill="#94a3b8" font-family="Helvetica, Arial, sans-serif" font-size="38">{safe_sub}</text>
  <text x="110" y="1265" fill="{accent}" font-family="Helvetica, Arial, sans-serif" font-weight="bold" font-size="34" letter-spacing="4">ENGLISH &amp; HINDI • 7-EPISODE ARCS</text>
</svg>
"""


def _write_single_feed(
    cfg: StudioConfig,
    episodes: list[dict[str, Any]],
    *,
    output_path: Path,
    feed_filename: str,
    title: str,
    description: str,
    language_tag: str,
    disclosure_notice: str,
) -> Path:
    show = cfg.show
    base_url = cfg.base_url
    cover_filename = str(show.get("cover_image_filename", "cover.svg"))
    disclosure_on = bool(show.get("digital_voice_disclosure", True))

    ET.register_namespace("itunes", ITUNES_NS)
    ET.register_namespace("atom", ATOM_NS)
    ET.register_namespace("spotify", SPOTIFY_NS)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    show_desc_out = (
        f"{disclosure_notice} {description}".strip()
        if disclosure_on and disclosure_notice and disclosure_notice.lower() not in description.lower()
        else description
    )

    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = str(show.get("website_url", base_url))
    ET.SubElement(channel, "language").text = language_tag
    ET.SubElement(channel, "copyright").text = str(show.get("copyright", f"© {datetime.now().year}"))
    ET.SubElement(channel, "description").text = show_desc_out
    ET.SubElement(channel, "lastBuildDate").text = _rfc2822(datetime.now(timezone.utc).isoformat())
    ET.SubElement(channel, "generator").text = "Spotify Audiobook Studio"

    feed_url = f"{base_url}/feed/{feed_filename}"
    ET.SubElement(channel, f"{{{ATOM_NS}}}link", {"href": feed_url, "rel": "self", "type": "application/rss+xml"})
    ET.SubElement(channel, f"{{{ITUNES_NS}}}author").text = str(show.get("author", "Creator"))
    ET.SubElement(channel, f"{{{ITUNES_NS}}}summary").text = show_desc_out
    ET.SubElement(channel, f"{{{ITUNES_NS}}}type").text = "episodic"
    ET.SubElement(channel, f"{{{ITUNES_NS}}}explicit").text = "true" if show.get("explicit") else "false"
    ET.SubElement(channel, f"{{{ITUNES_NS}}}image", {"href": f"{base_url}/feed/{cover_filename}"})

    owner = ET.SubElement(channel, f"{{{ITUNES_NS}}}owner")
    ET.SubElement(owner, f"{{{ITUNES_NS}}}name").text = str(show.get("author", "Creator"))
    ET.SubElement(owner, f"{{{ITUNES_NS}}}email").text = str(show.get("email", "creator@example.com"))

    cat_name = str(show.get("category", "Fiction"))
    sub_cat = str(show.get("subcategory", "")).strip()
    cat_el = ET.SubElement(channel, f"{{{ITUNES_NS}}}category", {"text": cat_name})
    if sub_cat:
        ET.SubElement(cat_el, f"{{{ITUNES_NS}}}category", {"text": sub_cat})

    ET.SubElement(channel, f"{{{SPOTIFY_NS}}}limit", {"recentCount": "100"})

    for ep in episodes:
        item = ET.SubElement(channel, "item")
        ep_lang = str(ep.get("language", "en")).lower()
        story_title = ep.get("story_title", "Series")
        ep_num = ep["episode_number"]
        total_eps = ep.get("total_episodes", 7)
        ep_label = "कड़ी" if ep_lang.startswith("hi") else "Ep"
        full_title = f"{story_title} — {ep_label} {ep_num}/{total_eps}: {ep['title']}"

        item_notice = (
            str(show.get("digital_voice_notice_hi", "यह एपिसोड डिजिटल आवाज़ द्वारा सुनाया गया है।"))
            if ep_lang.startswith("hi")
            else str(show.get("digital_voice_notice", "This episode is narrated by a digital voice."))
        )
        desc_parts = []
        if disclosure_on and item_notice:
            desc_parts.append(item_notice)
        lang_badge = "Hindi" if ep_lang.startswith("hi") else "English"
        desc_parts.append(f"[{lang_badge} • {ep.get('taste_name', 'Fiction')} • {story_title} • {ep_label} {ep_num}/{total_eps}]")
        desc_parts.append(ep["summary"])
        if ep.get("recap_from_previous"):
            desc_parts.append(f"Recap: {ep['recap_from_previous']}")
        desc_text = " ".join(p.strip() for p in desc_parts if p.strip())

        audio_url = f"{base_url}/audio/{ep['audio_filename']}"
        ET.SubElement(item, "title").text = full_title
        ET.SubElement(item, "description").text = desc_text
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = ep["guid"]
        ET.SubElement(item, "pubDate").text = _rfc2822(ep["published_at"])
        ET.SubElement(
            item,
            "enclosure",
            {
                "url": audio_url,
                "length": str(max(1, int(ep.get("audio_bytes", 1)))),
                "type": ep.get("audio_mime", "audio/mpeg"),
            },
        )
        ET.SubElement(item, f"{{{ITUNES_NS}}}title").text = full_title
        ET.SubElement(item, f"{{{ITUNES_NS}}}author").text = str(show.get("author", "Creator"))
        ET.SubElement(item, f"{{{ITUNES_NS}}}summary").text = desc_text
        ET.SubElement(item, f"{{{ITUNES_NS}}}duration").text = _format_duration(int(ep.get("duration_seconds", 0)))
        ET.SubElement(item, f"{{{ITUNES_NS}}}episodeType").text = "full"
        ET.SubElement(item, f"{{{ITUNES_NS}}}season").text = str(ep.get("season_number", 1))
        ET.SubElement(item, f"{{{ITUNES_NS}}}episode").text = str(ep_num)
        ET.SubElement(item, f"{{{ITUNES_NS}}}explicit").text = "true" if show.get("explicit") else "false"

    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    tree.write(str(output_path), encoding="utf-8", xml_declaration=True)
    return output_path


def build_rss_feed(cfg: StudioConfig, db: StudioDB) -> Path:
    """Write combined (`rss.xml`), English (`rss-en.xml`), and Hindi (`rss-hi.xml`) feeds."""
    cfg.ensure_dirs()
    show = cfg.show
    cover_filename = str(show.get("cover_image_filename", "cover.svg"))
    cover_path = cfg.feed_dir / cover_filename
    if not cover_path.exists() and cover_filename.endswith(".svg"):
        cover_path.write_text(
            generate_cover_svg(
                str(show.get("title", "Daily Serialized Stories")),
                str(show.get("subtitle", "English & Hindi • 7-Episode Arcs")),
            ),
            encoding="utf-8",
        )

    all_eps = db.list_episodes(limit=300)
    en_eps = [e for e in all_eps if not str(e.get("language", "en")).startswith("hi")]
    hi_eps = [e for e in all_eps if str(e.get("language", "en")).startswith("hi")]

    notice_en = str(show.get("digital_voice_notice", "This episode is narrated by a digital voice.")).strip()
    notice_hi = str(show.get("digital_voice_notice_hi", "यह एपिसोड डिजिटल आवाज़ द्वारा सुनाया गया है।")).strip()

    _write_single_feed(
        cfg,
        all_eps,
        output_path=cfg.rss_path,
        feed_filename="rss.xml",
        title=str(show.get("title", "Midnight Chapters")),
        description=str(show.get("description", "Daily serialized audiobook stories in English and Hindi.")),
        language_tag=str(show.get("language", "en-us")),
        disclosure_notice=notice_en,
    )
    _write_single_feed(
        cfg,
        en_eps,
        output_path=cfg.rss_path_en,
        feed_filename="rss-en.xml",
        title=f"{show.get('title', 'Midnight Chapters')} (English)",
        description=str(show.get("description", "Daily English serialized audiobook stories.")),
        language_tag="en-us",
        disclosure_notice=notice_en,
    )
    _write_single_feed(
        cfg,
        hi_eps,
        output_path=cfg.rss_path_hi,
        feed_filename="rss-hi.xml",
        title=str(show.get("title_hi", f"{show.get('title', 'Midnight Chapters')} (हिंदी)")),
        description=str(show.get("description_hi", "दैनिक हिंदी धारावाहिक ऑडियो कहानियाँ।")),
        language_tag="hi-in",
        disclosure_notice=notice_hi,
    )
    return cfg.rss_path


def validate_rss_feed(rss_path: Path) -> dict[str, Any]:
    issues: list[str] = []
    if not rss_path.exists():
        return {"valid": False, "item_count": 0, "issues": [f"RSS file not found: {rss_path}"]}
    try:
        tree = ET.parse(str(rss_path))
    except ET.ParseError as exc:
        return {"valid": False, "item_count": 0, "issues": [f"Invalid XML: {exc}"]}

    root = tree.getroot()
    channel = root.find("channel")
    if channel is None:
        return {"valid": False, "item_count": 0, "issues": ["Missing <channel> element."]}

    for required in ("title", "description", "language"):
        el = channel.find(required)
        if el is None or not (el.text or "").strip():
            issues.append(f"Missing required channel <{required}>.")

    if channel.find(f"{{{ITUNES_NS}}}image") is None:
        issues.append("Missing <itunes:image> cover art tag.")
    if channel.find(f"{{{ITUNES_NS}}}category") is None:
        issues.append("Missing <itunes:category> tag.")

    items = channel.findall("item")
    for idx, item in enumerate(items, start=1):
        enc = item.find("enclosure")
        if enc is None or not enc.attrib.get("url"):
            issues.append(f"Item #{idx} missing <enclosure url=...>")
        if item.find("guid") is None:
            issues.append(f"Item #{idx} missing <guid>.")
        if item.find("title") is None:
            issues.append(f"Item #{idx} missing <title>.")

    return {"valid": len(issues) == 0, "item_count": len(items), "issues": issues}
