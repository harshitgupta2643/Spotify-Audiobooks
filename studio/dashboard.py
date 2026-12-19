"""Zero-dependency Web Control, Spotify Settings, Earnings/Analytics & Weekly Review Dashboard."""

from __future__ import annotations

import csv
import io
import json
import mimetypes
import os
import shutil
import zipfile
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from studio.audiobook_bundler import bundle_story_as_audiobook
from studio.config import StudioConfig, save_dotenv_values, update_config_toml
from studio.db import StudioDB
from studio.pipeline import publish_episode_now, regenerate_episode, run_daily_cycle
from studio.publisher import sync_published_feed
from studio.rss import build_rss_feed, validate_rss_feed
from studio.spotify_client import SpotifyClient
from studio.weekly_review import generate_weekly_review


def _safe_file(base_dir: Path, rel_name: str) -> Path | None:
    if not rel_name or "/" in rel_name or "\\" in rel_name or ".." in rel_name:
        return None
    candidate = (base_dir / rel_name).resolve()
    if candidate.parent != base_dir.resolve() or not candidate.is_file():
        return None
    return candidate


def _remove_episode_audio(cfg: StudioConfig, filename: str) -> None:
    if not filename or Path(filename).name != filename:
        return
    audio_root = cfg.audio_dir.resolve()
    target = (audio_root / filename).resolve()
    if target.parent == audio_root and target.is_file():
        target.unlink()


def _remove_story_bundle(cfg: StudioConfig, bundle_path: str) -> None:
    if not bundle_path:
        return
    root = cfg.audiobooks_dir.resolve()
    target = Path(bundle_path).expanduser().resolve()
    if target.parent == root and target.is_dir():
        shutil.rmtree(target)


def _guess_mime(path: Path) -> str:
    if path.suffix == ".xml":
        return "application/rss+xml; charset=utf-8"
    if path.suffix == ".svg":
        return "image/svg+xml"
    if path.suffix == ".m4a":
        return "audio/mp4"
    if path.suffix == ".mp3":
        return "audio/mpeg"
    if path.suffix == ".wav":
        return "audio/wav"
    if path.suffix == ".html":
        return "text/html; charset=utf-8"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _secret_status(key: str) -> dict[str, Any]:
    val = os.environ.get(key, "").strip()
    return {"set": bool(val), "hint": (val[:4] + "••••" + val[-2:]) if len(val) > 8 else ("••••" if val else "")}


DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Spotify Audiobook Studio — Bilingual Control & Analytics</title>
<style>
  :root {
    --bg: #070d18; --panel: #0f172a; --panel-2: #162036; --border: #1f2d48;
    --text: #e2e8f0; --muted: #94a3b8; --green: #1db954; --green-dark: #169c46;
    --amber: #f59e0b; --rose: #fb7185; --sky: #38bdf8; --violet: #a78bfa;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', sans-serif;
    background: radial-gradient(circle at top right, #11243f 0%, var(--bg) 42%);
    color: var(--text); min-height: 100vh;
  }
  header {
    display: flex; flex-wrap: wrap; gap: 14px; align-items: center; justify-content: space-between;
    padding: 16px 24px; border-bottom: 1px solid var(--border); background: rgba(7,13,24,0.88);
    position: sticky; top: 0; backdrop-filter: blur(10px); z-index: 20;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .dot { width: 13px; height: 13px; border-radius: 50%; background: var(--green); box-shadow: 0 0 14px rgba(29,185,84,0.75); }
  .dot.paused { background: var(--amber); box-shadow: 0 0 14px rgba(245,158,11,0.65); }
  .dot.stopped { background: var(--rose); box-shadow: 0 0 14px rgba(251,113,133,0.65); }
  .brand h1 { font-size: 17px; margin: 0; }
  .brand small { color: var(--muted); font-size: 12px; }
  .controls { display: flex; flex-wrap: wrap; gap: 7px; }
  button {
    border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
    padding: 8px 13px; border-radius: 8px; font-size: 12px; font-weight: 600; cursor: pointer; transition: 0.15s;
  }
  button:hover { border-color: #3b537e; transform: translateY(-1px); }
  button.primary { background: var(--green); color: #052010; border-color: var(--green); }
  button.primary:hover { background: var(--green-dark); }
  button.warn { border-color: rgba(245,158,11,0.5); color: var(--amber); }
  button.danger { border-color: rgba(251,113,133,0.5); color: var(--rose); }
  main { max-width: 1300px; margin: 0 auto; padding: 20px 24px 60px; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 18px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 17px; }
  .stat-label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; }
  .stat-value { font-size: 24px; font-weight: 700; margin-top: 6px; }
  .stat-sub { color: var(--muted); font-size: 11px; margin-top: 3px; }
  .green { color: var(--green); }
  .sky { color: var(--sky); }
  .amber { color: var(--amber); }
  .tabs { display: flex; gap: 7px; flex-wrap: wrap; margin-bottom: 16px; }
  .tab { background: transparent; border: 1px solid var(--border); color: var(--muted); padding: 9px 14px; }
  .tab.active { background: var(--panel-2); color: var(--text); border-color: var(--green); }
  .panel { display: none; }
  .panel.active { display: block; }
  .grid-2 { display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; }
  .grid-2-eq { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  .grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
  @media (max-width: 920px) { .grid-2, .grid-2-eq, .grid-3 { grid-template-columns: 1fr; } }
  .progress-wrap { height: 9px; background: #0a1020; border-radius: 999px; overflow: hidden; margin: 10px 0; }
  .progress-bar { height: 100%; background: linear-gradient(90deg, var(--green), var(--sky)); transition: width 0.3s; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: rgba(56,189,248,0.14); color: var(--sky); margin-right: 4px; }
  .badge.ok { background: rgba(29,185,84,0.16); color: var(--green); }
  .badge.hi { background: rgba(167,139,250,0.18); color: var(--violet); }
  .badge.warn { background: rgba(245,158,11,0.16); color: var(--amber); }
  .badge.err { background: rgba(251,113,133,0.16); color: var(--rose); }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 9px 8px; border-bottom: 1px solid var(--border); text-align: left; font-size: 12.5px; vertical-align: top; }
  th { color: var(--muted); font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; }
  audio { height: 30px; max-width: 220px; }
  input, select, textarea {
    width: 100%; background: #0a1020; border: 1px solid var(--border); color: var(--text);
    padding: 8px 10px; border-radius: 8px; font-size: 13px; margin-top: 4px; margin-bottom: 10px;
  }
  label.field { display: block; color: var(--muted); font-size: 11.5px; font-weight: 600; }
  .hint { color: var(--muted); font-size: 11.5px; line-height: 1.5; margin: 2px 0 10px; }
  .muted { color: var(--muted); font-size: 13px; }
  pre { background: #080e1c; border: 1px solid var(--border); border-radius: 10px; padding: 14px; white-space: pre-wrap; font-size: 13px; line-height: 1.55; max-height: 360px; overflow: auto; }
  .url-box { display: flex; gap: 8px; align-items: center; background: #080e1c; border: 1px solid var(--border); padding: 9px 12px; border-radius: 9px; font-family: ui-monospace, monospace; font-size: 12px; margin: 8px 0; }
  .url-box span { flex: 1; overflow-wrap: anywhere; }
  .toast { position: fixed; bottom: 20px; right: 20px; background: #14223b; border: 1px solid var(--green); color: var(--text); padding: 12px 16px; border-radius: 10px; font-size: 13px; opacity: 0; pointer-events: none; transition: opacity 0.25s; max-width: 460px; box-shadow: 0 12px 32px rgba(0,0,0,0.45); z-index: 50; }
  .toast.show { opacity: 1; }
  .note-box { background: rgba(56,189,248,0.08); border: 1px solid rgba(56,189,248,0.28); border-radius: 10px; padding: 11px 14px; font-size: 12px; line-height: 1.55; margin-bottom: 14px; }
  .chart-wrap { background: #080e1c; border: 1px solid var(--border); border-radius: 10px; padding: 12px; min-height: 185px; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div id="statusDot" class="dot"></div>
    <div>
      <h1>Spotify Audiobook Studio</h1>
      <small id="showSubtitle">English &amp; Hindi 7-episode story agent</small>
    </div>
  </div>
  <div class="controls">
    <button onclick="setStatus('running')" class="primary">Resume</button>
    <button onclick="setStatus('paused')" class="warn">Pause</button>
    <button onclick="setStatus('stopped')" class="danger">Stop</button>
    <button onclick="runNextEpisode(null)">+ Generate Next (EN+HI)</button>
    <button onclick="runNextEpisode('en')">+ EN</button>
    <button onclick="runNextEpisode('hi')">+ HI</button>
    <button onclick="generateReview()">Weekly Review</button>
  </div>
</header>

<main>
  <div id="statsGrid" class="stats"></div>

  <div class="tabs">
    <button class="tab active" data-tab="overview">Overview &amp; Active Stories</button>
    <button class="tab" data-tab="analytics">Earnings, Views &amp; Followers</button>
    <button class="tab" data-tab="episodes">Episodes &amp; Audio Player</button>
    <button class="tab" data-tab="stories">Story Arcs &amp; Audiobooks</button>
    <button class="tab" data-tab="reviews">Weekly Reviews</button>
    <button class="tab" data-tab="settings">Settings &amp; Spotify Account</button>
    <button class="tab" data-tab="rss">RSS Feeds &amp; Setup</button>
  </div>

  <!-- OVERVIEW -->
  <section id="tab-overview" class="panel active">
    <div class="grid-2">
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Active Story Arcs (English &amp; Hindi)</div>
        <div id="activeStoriesBox">Loading...</div>
      </div>
      <div class="card">
        <div class="stat-label">Queue a Custom Story Idea</div>
        <p class="muted" style="font-size:12px; margin:5px 0 10px;">Steer the next English or Hindi story arc once the current 7 episodes finish.</p>
        <form onsubmit="submitIdea(event)">
          <label class="field">Language</label>
          <select id="ideaLang"><option value="en">English</option><option value="hi">Hindi (हिंदी)</option></select>
          <label class="field">Title</label>
          <input id="ideaTitle" required placeholder="e.g. The Clockmaker of Monsoon Lane / बारिश की घड़ीसाज़"/>
          <label class="field">Taste / Genre</label>
          <select id="ideaTaste"></select>
          <label class="field">Premise</label>
          <textarea id="ideaPremise" rows="2" required placeholder="Short hook for the 7-episode arc..."></textarea>
          <button type="submit" class="primary">Queue Idea</button>
        </form>
        <div id="queuedIdeasList" style="margin-top:10px;"></div>
      </div>
    </div>
    <div class="card" style="margin-top:16px;">
      <div class="stat-label">Recent Automation Runs</div>
      <div id="runsBox" style="margin-top:8px;"></div>
    </div>
  </section>

  <!-- EARNINGS & ANALYTICS -->
  <section id="tab-analytics" class="panel">
    <div class="note-box">
      <strong>About Spotify account analytics:</strong> Spotify's public Web API does <em>not</em> provide creator earnings, audience followers/following, or per-episode stream counts. Those are available only in <strong>Spotify for Creators</strong> (creators.spotify.com) or <strong>Spotify for Authors</strong> (authors.spotify.com), and are not currently exposed to this integration. Import a CSV or enter snapshots below; displayed metrics are labeled with their source.
    </div>

    <div id="analyticsKpis" class="stats"></div>

    <div class="grid-3" style="margin-bottom:16px;">
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Earnings Over Time</div>
        <div id="chartEarnings" class="chart-wrap"></div>
      </div>
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Plays / Views Over Time</div>
        <div id="chartPlays" class="chart-wrap"></div>
      </div>
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Followers Growth</div>
        <div id="chartFollowers" class="chart-wrap"></div>
      </div>
    </div>

    <div class="grid-2-eq" style="margin-bottom:16px;">
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Hindi vs English Performance</div>
        <div id="langPerfBox"></div>
      </div>
      <div class="card">
        <div class="stat-label" style="margin-bottom:8px;">Add / Update Weekly Metrics</div>
        <form onsubmit="submitMetrics(event)">
          <div class="grid-2-eq" style="gap:10px;">
            <div><label class="field">Date</label><input type="date" id="mDate" required/></div>
            <div><label class="field">Language</label><select id="mLang"><option value="all">All (Combined)</option><option value="en">English</option><option value="hi">Hindi</option></select></div>
            <div><label class="field">Plays / Views</label><input type="number" id="mPlays" min="0" value="0"/></div>
            <div><label class="field">Unique Listeners</label><input type="number" id="mListeners" min="0" value="0"/></div>
            <div><label class="field">Total Followers</label><input type="number" id="mFollowers" min="0" value="0"/></div>
            <div><label class="field">Earnings (<span id="mCurr">INR</span>)</label><input type="number" step="0.01" id="mEarnings" min="0" value="0"/></div>
          </div>
          <label class="field">Avg Completion Rate (%)</label>
          <input type="number" step="0.1" id="mComp" min="0" max="100" value="0"/>
          <label class="field">Notes (optional)</label>
          <input id="mNotes" placeholder="e.g. Week 51 Spotify for Creators snapshot"/>
          <button type="submit" class="primary">Save Metrics Snapshot</button>
        </form>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;">
      <div class="stat-label">Import CSV from Spotify for Creators / Authors</div>
      <p class="hint">Paste CSV lines with header: <code>date,language,plays,unique_listeners,followers,earnings,completion_rate,notes</code></p>
      <textarea id="csvImportText" rows="4" placeholder="date,language,plays,unique_listeners,followers,earnings,completion_rate,notes&#10;2026-12-18,en,1250,640,210,850.50,68.5,Week 1 EN&#10;2026-12-18,hi,1890,920,340,1240.00,72.1,Week 1 HI"></textarea>
      <button onclick="importCsv()">Import CSV Rows</button>
    </div>

    <div class="card">
      <div class="stat-label" style="margin-bottom:8px;">Recent Metrics History</div>
      <table>
        <thead><tr><th>Date</th><th>Lang</th><th>Plays</th><th>Listeners</th><th>Followers</th><th>Earnings</th><th>Completion</th><th>Source</th></tr></thead>
        <tbody id="snapshotsBody"></tbody>
      </table>
    </div>
  </section>

  <!-- EPISODES -->
  <section id="tab-episodes" class="panel">
    <div class="card" id="spotifyCatalogCard" style="margin-bottom:16px;">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
        <div>
          <div class="stat-label">Spotify Live Catalog Feed</div>
          <div id="spotifyFeedUpdated" class="hint" style="margin:5px 0 0;">Not refreshed yet.</div>
        </div>
        <button id="spotifyRefreshButton" onclick="refreshSpotifyFeed()" class="primary">Refresh from Spotify</button>
      </div>
      <p class="hint" style="margin-top:10px;">Shows and episodes visible in Spotify's public catalog, plus local publishing progress. Spotify catalog visibility confirms ingestion; “Feed published” only means this studio sent the RSS feed to its configured host.</p>
      <div id="spotifyFeedBody" class="muted">Connect Spotify and refresh to load the public catalog.</div>
    </div>
    <div class="card" id="episodePublishCard">
      <p class="hint">Use <strong>Post / Sync</strong> to immediately rebuild the RSS feed and sync the episode audio to your configured host. Spotify then ingests it on its next crawl; direct Spotify upload is not available. Daily automation already syncs new episodes at the configured publish time.</p>
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
        <div class="stat-label" id="episodeListTitle">Published Episodes (Real Spoken Audio)</div>
        <div>
          <button onclick="setEpFilter('all')" id="fAll">All</button>
          <button onclick="setEpFilter('en')" id="fEn">English</button>
          <button onclick="setEpFilter('hi')" id="fHi">Hindi (हिंदी)</button>
        </div>
      </div>
      <div style="overflow-x:auto;">
        <table>
          <thead><tr><th>#</th><th>Lang</th><th>Date</th><th>Story / Episode</th><th>Length &amp; Voice</th><th>Audio Player</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody id="episodesBody"></tbody>
        </table>
      </div>
      <div id="scriptDrawer" style="display:none; margin-top:16px;">
        <h3 id="scriptTitle" style="margin:0 0 8px;"></h3>
        <pre id="scriptContent"></pre>
      </div>
    </div>
  </section>

  <!-- STORIES -->
  <section id="tab-stories" class="panel">
    <div class="card">
      <div class="stat-label" style="margin-bottom:10px;">All Story Arcs &amp; Completed Audiobook Bundles</div>
      <div id="storiesList"></div>
    </div>
  </section>

  <!-- WEEKLY REVIEWS -->
  <section id="tab-reviews" class="panel">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:12px;">
        <div class="stat-label">Weekly Review Digests</div>
        <button onclick="generateReview()" class="primary">Generate Fresh Review</button>
      </div>
      <div id="reviewsList"></div>
    </div>
  </section>

  <!-- SETTINGS & SPOTIFY ACCOUNT -->
  <section id="tab-settings" class="panel">
    <div class="note-box">
      <strong>Where do your Spotify credentials live?</strong> You never need to enter your Spotify password.
      Non-secret settings save to <code>config.toml</code>. API keys &amp; secrets save securely to your local <code>.env</code> file (file permission <code>0600</code>, gitignored).<br/>
      1. Go to <strong>developer.spotify.com/dashboard</strong> &rarr; Create App &rarr; copy <strong>Client ID</strong> &amp; <strong>Client Secret</strong>.<br/>
      2. Open your show on Spotify and copy the ID after <code>open.spotify.com/show/</code> for English &amp; Hindi shows.
    </div>
    <form onsubmit="saveSettings(event)">
      <div class="grid-2-eq">
        <div class="card">
          <div class="stat-label" style="margin-bottom:10px;">Spotify Account Integration</div>
          <label class="field"><input type="checkbox" id="sEnabled" style="width:auto; margin-right:6px;"/>Enable Spotify Web API Sync &amp; Monitoring</label>
          <label class="field">English Spotify Show ID</label>
          <input id="sShowId" placeholder="e.g. 4rOoJ6Egrf8K2IrywzwOMk"/>
          <label class="field">Hindi Spotify Show ID (optional, if separate show)</label>
          <input id="sShowIdHi" placeholder="e.g. 2xY9..."/>
          <label class="field">Market Code</label>
          <input id="sMarket" placeholder="IN or US"/>
          <label class="field">SPOTIFY_CLIENT_ID <span id="secSpId" class="badge"></span></label>
          <input id="envSpotifyId" type="password" placeholder="Leave blank to keep current value"/>
          <label class="field">SPOTIFY_CLIENT_SECRET <span id="secSpSec" class="badge"></span></label>
          <input id="envSpotifySecret" type="password" placeholder="Leave blank to keep current value"/>
          <button type="button" onclick="testSpotify()" style="margin-top:4px;">Test Spotify Connection</button>
          <div id="spotifyTestOut" class="hint" style="margin-top:8px;"></div>
        </div>

        <div class="card">
          <div class="stat-label" style="margin-bottom:10px;">Languages, Voices (TTS) &amp; AI Writer</div>
          <label class="field">Language Mode</label>
          <select id="sLangMode">
            <option value="both">Both English + Hindi every day</option>
            <option value="alternate">Alternate story arcs (EN &rarr; HI &rarr; EN)</option>
            <option value="en">English only</option>
            <option value="hi">Hindi only</option>
          </select>
          <label class="field">Narration (TTS) Provider</label>
          <select id="sTtsProvider">
            <option value="macos_say">macOS Built-in Voices (FREE — Rishi EN + Lekha HI!)</option>
            <option value="edge_tts">Edge TTS Neural MP3 (FREE — pip install edge-tts)</option>
            <option value="elevenlabs">ElevenLabs MP3 (Needs API key — Spotify partner)</option>
            <option value="openai">OpenAI TTS MP3 (Needs API key)</option>
            <option value="demo_wav">Demo 4-sec chime (testing only)</option>
          </select>
          <div class="grid-2-eq" style="gap:10px;">
            <div><label class="field">Default English Voice</label><input id="sVoiceEn" placeholder="Rishi / Samantha / Daniel"/></div>
            <div><label class="field">Default Hindi Voice</label><input id="sVoiceHi" placeholder="Lekha"/></div>
          </div>
          <label class="field">Story Writer (LLM) Provider</label>
          <select id="sLlmProvider">
            <option value="mock">Mock (Offline Bilingual Demo Stories)</option>
            <option value="gemini">Google Gemini (Recommended)</option>
            <option value="openai">OpenAI GPT</option>
            <option value="anthropic">Anthropic Claude</option>
          </select>
          <label class="field">Audiobook Cover Image Provider</label>
          <select id="sImageProvider">
            <option value="cloudflare">Cloudflare Workers AI (FLUX.1 schnell — free daily allocation)</option>
            <option value="openai">OpenAI GPT Image (paid API)</option>
          </select>
          <label class="field">CLOUDFLARE_ACCOUNT_ID <span id="secCfAccount" class="badge"></span></label>
          <input id="envCloudflareAccount" type="password" placeholder="Cloudflare account ID; leave blank to keep current value"/>
          <label class="field">CLOUDFLARE_API_TOKEN <span id="secCfToken" class="badge"></span></label>
          <input id="envCloudflareToken" type="password" placeholder="Workers AI API token; leave blank to keep current value"/>
          <span class="hint">Create a Workers AI token with Workers AI Read permission in Cloudflare, then save these credentials and click Generate / Regenerate Cover Image.</span>
          <label class="field">GEMINI_API_KEY <span id="secGem" class="badge"></span></label>
          <input id="envGemini" type="password" placeholder="Leave blank to keep current value"/>
          <label class="field">OPENAI_API_KEY <span id="secOai" class="badge"></span></label>
          <input id="envOpenai" type="password" placeholder="Leave blank to keep current value"/>
          <label class="field">ELEVENLABS_API_KEY <span id="secEl" class="badge"></span></label>
          <input id="envEleven" type="password" placeholder="Leave blank to keep current value"/>
          <label class="field">ELEVENLABS_DEFAULT_VOICE_ID <span id="secElVoice" class="badge"></span></label>
          <input id="envElevenVoiceId" type="password" placeholder="ElevenLabs voice ID; leave blank to keep current value"/>
        </div>
      </div>

      <div class="card" style="margin-top:16px;">
        <div class="stat-label" style="margin-bottom:10px;">Schedule, Currency &amp; Public Hosting</div>
        <div class="grid-3">
          <div><label class="field">Daily Publish Time (24h)</label><input id="sDailyTime" placeholder="08:00"/></div>
          <div><label class="field">Episodes Per Story</label><input id="sEpsPerStory" type="number" min="2" max="30"/></div>
          <div><label class="field">Currency</label><select id="sCurrency"><option value="INR">INR (₹)</option><option value="USD">USD ($)</option><option value="EUR">EUR (€)</option></select></div>
        </div>
        <div class="grid-3">
          <div><label class="field">Publishing Mode</label><select id="sPubMode"><option value="spotify_authors">Spotify for Authors — full audiobooks only (manual portal upload)</option><option value="local">local (testing)</option><option value="github_pages">github_pages (podcast RSS hosting)</option><option value="s3">s3 / Cloudflare R2 (podcast RSS hosting)</option></select></div>
          <div><label class="field">Public Base URL</label><input id="sBaseUrl" placeholder="https://you.github.io/audiobooks"/></div>
          <div><label class="field">GitHub Pages Folder (if used)</label><input id="sPubDir" placeholder="/path/to/pages-repo"/></div>
        </div>
        <p class="hint">Spotify for Authors mode generates chapters privately and creates a complete audiobook bundle when the story finishes. It does not publish these chapters as podcast episodes; upload the finished bundle manually at authors.spotify.com.</p>
        <p class="hint">For S3/R2, set a public HTTPS base URL that includes your prefix (for example, https://media.example.com/podcast). Spotify needs public read access to the RSS and audio; keep write credentials private.</p>
        <div class="grid-3">
          <div><label class="field">S3 Bucket</label><input id="sS3Bucket" placeholder="my-podcast-bucket"/></div>
          <div><label class="field">S3 Prefix</label><input id="sS3Prefix" placeholder="podcast"/></div>
          <div><label class="field">S3 Region</label><input id="sS3Region" placeholder="auto for R2; AWS region for S3"/></div>
        </div>
        <div class="grid-3">
          <div><label class="field">S3 Endpoint URL (R2/custom endpoint)</label><input id="sS3Endpoint" placeholder="https://&lt;account-id&gt;.r2.cloudflarestorage.com"/></div>
          <div><label class="field">S3_ACCESS_KEY_ID <span id="secS3Id" class="badge"></span></label><input id="envS3AccessKey" type="password" placeholder="Leave blank to keep current value"/></div>
          <div><label class="field">S3_SECRET_ACCESS_KEY <span id="secS3Secret" class="badge"></span></label><input id="envS3SecretKey" type="password" placeholder="Leave blank to keep current value"/></div>
        </div>
        <button type="submit" class="primary">Save All Settings</button>
      </div>
    </form>
  </section>

  <!-- RSS FEEDS -->
  <section id="tab-rss" class="panel">
    <div class="card">
      <div class="stat-label" style="margin-bottom:8px;">Your Spotify RSS Feeds (Submit once in creators.spotify.com)</div>
      <p class="muted">You can run <strong>one combined show</strong> on Spotify or <strong>separate English &amp; Hindi shows</strong> using the dedicated feeds below:</p>
      <div id="rssFeedsList"></div>
    </div>
  </section>
</main>

<div id="toast" class="toast"></div>

<script>
let STATE = null;
let EP_FILTER = 'all';
let SPOTIFY_LIVE = null;

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 4000);
}
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}
function fmtMoney(val, curr) {
  const sym = curr === 'INR' ? '₹' : (curr === 'USD' ? '$' : (curr === 'EUR' ? '€' : curr + ' '));
  return sym + Number(val || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function fmtDur(sec) {
  const s = Math.max(0, Number(sec || 0));
  const m = Math.floor(s / 60), r = Math.floor(s % 60);
  return `${m}:${String(r).padStart(2, '0')}`;
}
function renderBarChart(elId, points, valueKey, color, suffix='') {
  const el = document.getElementById(elId);
  if (!points || points.length === 0) {
    el.innerHTML = '<div class="muted" style="padding:55px 10px; text-align:center; font-size:12px;">No metrics yet — add a snapshot below</div>';
    return;
  }
  const vals = points.map(p => Number(p[valueKey] || 0));
  const maxV = Math.max(1, ...vals);
  const w = 320, h = 150, pad = 22, bw = Math.max(10, Math.floor((w - pad * 2) / points.length) - 4);
  const bars = points.map((p, i) => {
    const v = Number(p[valueKey] || 0);
    const bh = Math.max(2, ((h - pad * 2) * v) / maxV);
    const x = pad + i * ((w - pad * 2) / points.length) + 2;
    const y = h - pad - bh;
    const lbl = String(p.snapshot_date || '').slice(5);
    return `<g>
      <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw}" height="${bh.toFixed(1)}" rx="3" fill="${color}" opacity="0.88">
        <title>${esc(p.snapshot_date)}: ${v}${suffix}</title>
      </rect>
      <text x="${(x + bw/2).toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#64748b" font-size="9">${esc(lbl)}</text>
    </g>`;
  }).join('');
  el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="155">
    <text x="${pad}" y="14" fill="#94a3b8" font-size="10">Peak: ${maxV.toLocaleString()}${suffix}</text>
    <line x1="${pad}" y1="${h-pad}" x2="${w-pad}" y2="${h-pad}" stroke="#1f2d48"/>
    ${bars}
  </svg>`;
}

document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById('tab-' + btn.dataset.tab).classList.add('active');
  });
});

async function api(path, method='GET', body=null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

async function loadState() {
  STATE = await api('/api/state');
  render();
}

function setBadge(id, info) {
  const el = document.getElementById(id);
  if (info && info.set) {
    el.className = 'badge ok'; el.textContent = 'Set ' + info.hint;
  } else {
    el.className = 'badge warn'; el.textContent = 'Not set';
  }
}

function render() {
  const s = STATE.stats;
  const a = STATE.analytics;
  const curr = s.currency || 'INR';
  const authorsOnly = STATE.settings.publishing_mode === 'spotify_authors';
  document.querySelector('[data-tab="episodes"]').textContent = authorsOnly ? 'Audiobook Chapters' : 'Episodes & Audio Player';
  document.querySelector('[data-tab="rss"]').style.display = authorsOnly ? 'none' : '';

  const dot = document.getElementById('statusDot');
  dot.className = 'dot ' + (s.automation_status === 'running' ? '' : s.automation_status);
  document.getElementById('showSubtitle').textContent =
    `${STATE.settings.show_title} • Mode: ${STATE.settings.language_mode} • TTS: ${STATE.settings.tts_provider} • Daily @ ${STATE.settings.daily_time}`;

  const topCards = [
    ['Agent Status', s.automation_status.toUpperCase(), s.automation_status === 'running' ? 'green' : '', `Daily @ ${STATE.settings.daily_time}`],
    ['Earnings', fmtMoney(s.total_earnings, curr), 'green', a.has_data ? `Source: ${a.latest_source}` : 'Add in Analytics tab'],
    ['Views / Plays', Number(s.total_plays || 0).toLocaleString(), 'sky', `${a.avg_completion_rate}% avg completion`],
    ['Followers', Number(s.followers || 0).toLocaleString(), 'amber', `${a.total_unique_listeners.toLocaleString()} unique listeners`],
    [authorsOnly ? 'Audiobook Chapters' : 'Episodes', s.total_episodes, 'green', `EN: ${s.en_episodes} • HI: ${s.hi_episodes}`],
    authorsOnly
      ? ['Completed Audiobooks', s.completed_stories, 'sky', 'Upload finished story bundles in Spotify for Authors']
      : ['Episodes in Spotify', spotifyCatalogEpisodeCount(), 'sky', `${Number(s.synced_episodes || 0)} matched to local episodes`],
    ['Completed Books', s.completed_stories, '', `${s.total_duration_minutes} min total audio`],
  ];
  document.getElementById('statsGrid').innerHTML = topCards.map(([label, val, cls, sub]) =>
    `<div class="card"><div class="stat-label">${esc(label)}</div><div class="stat-value ${cls}">${esc(val)}</div><div class="stat-sub">${esc(sub)}</div></div>`
  ).join('');
  document.getElementById('spotifyCatalogCard').style.display = authorsOnly ? 'none' : '';
  document.getElementById('episodePublishCard').querySelector('.hint').style.display = authorsOnly ? 'none' : '';
  document.getElementById('episodeListTitle').textContent = authorsOnly
    ? 'Story Chapters (internal audiobook chapters; not published as podcast episodes)'
    : 'Published Episodes (Real Spoken Audio)';

  // Taste select
  const sel = document.getElementById('ideaTaste');
  if (sel.options.length === 0) {
    STATE.tastes.forEach(t => {
      const opt = document.createElement('option');
      opt.value = t.id; opt.textContent = t.name; sel.appendChild(opt);
    });
  }

  // Active stories (EN + HI)
  const actives = STATE.active_stories || [];
  document.getElementById('activeStoriesBox').innerHTML = actives.length
    ? actives.map(st => {
        const pct = Math.round((st.episode_count / st.total_episodes) * 100);
        const lBadge = st.language === 'hi' ? '<span class="badge hi">Hindi हिंदी</span>' : '<span class="badge">English</span>';
        return `<div style="padding:12px 0; border-bottom:1px solid var(--border);">
          ${lBadge}<span class="badge">${esc(st.taste_name)}</span>
          <h3 style="margin:6px 0 4px;">${esc(st.title)}</h3>
          <p class="muted" style="font-size:12px; margin:0 0 8px;">${esc(st.logline)}</p>
          <div style="display:flex; justify-content:space-between; font-size:11.5px;"><span>Episode ${st.episode_count}/${st.total_episodes}</span><span>${pct}%</span></div>
          <div class="progress-wrap"><div class="progress-bar" style="width:${pct}%"></div></div>
          <p class="muted" style="font-size:11.5px; margin:0;"><strong>Continuity:</strong> ${esc(st.running_summary || 'Opens on Episode 1.')}</p>
        </div>`;
      }).join('')
    : '<p class="muted">No active story right now. A new story launches automatically on the next run.</p>';

  // Queued ideas
  document.getElementById('queuedIdeasList').innerHTML = STATE.queued_ideas.length
    ? '<div class="stat-label" style="margin-bottom:4px;">Queued Ideas</div>' +
      STATE.queued_ideas.map(q => `<div style="padding:6px 0; border-bottom:1px solid var(--border); font-size:12px;">
        <span class="badge ${q.language==='hi'?'hi':''}">${esc(q.language.toUpperCase())}</span><strong>${esc(q.title)}</strong>
        <div class="muted" style="font-size:11.5px;">${esc(q.premise)}</div></div>`).join('')
    : '';

  // Runs
  document.getElementById('runsBox').innerHTML = STATE.runs.slice(0, 12).map(r => {
    const cls = r.status === 'success' ? 'ok' : (r.status === 'skipped' ? 'warn' : 'err');
    return `<div style="display:flex; gap:9px; align-items:center; padding:6px 0; border-bottom:1px solid var(--border); font-size:12.5px;">
      <span class="badge ${cls}">${esc(r.status)}</span>
      <span class="muted" style="font-size:11.5px; min-width:125px;">${esc(r.created_at.slice(0,19).replace('T',' '))}</span>
      <span>${esc(r.message)}</span></div>`;
  }).join('') || '<p class="muted">No runs yet.</p>';

  // Analytics tab
  document.getElementById('mCurr').textContent = curr;
  if (!document.getElementById('mDate').value) {
    document.getElementById('mDate').value = new Date().toISOString().slice(0, 10);
  }
  document.getElementById('analyticsKpis').innerHTML = [
    ['Total Earnings', fmtMoney(a.total_earnings, curr), 'green', `RPM: ${fmtMoney(a.rpm_per_1k, curr)} / 1k plays`],
    ['Total Plays / Views', Number(a.total_plays).toLocaleString(), 'sky', `${a.total_unique_listeners.toLocaleString()} listeners`],
    ['Followers', Number(a.followers).toLocaleString(), 'amber', `Snapshots: ${a.snapshots_count}`],
    ['Avg Completion', a.avg_completion_rate + '%', '', `Source: ${a.latest_source}`],
  ].map(([l,v,c,sub]) => `<div class="card"><div class="stat-label">${esc(l)}</div><div class="stat-value ${c}">${esc(v)}</div><div class="stat-sub">${esc(sub)}</div></div>`).join('');

  renderBarChart('chartEarnings', a.timeline, 'earnings', '#1db954');
  renderBarChart('chartPlays', a.timeline, 'plays', '#38bdf8');
  renderBarChart('chartFollowers', a.timeline, 'followers', '#f59e0b');

  const bl = a.by_language || {};
  document.getElementById('langPerfBox').innerHTML = ['en', 'hi'].map(code => {
    const info = bl[code] || { episodes: 0, minutes: 0, plays: 0, earnings: 0, followers: 0 };
    const name = code === 'hi' ? 'Hindi (हिन्दी)' : 'English';
    return `<div style="padding:12px; border:1px solid var(--border); border-radius:10px; margin-bottom:10px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <strong>${name}</strong><span class="badge ${code==='hi'?'hi':''}">${info.episodes} eps • ${info.minutes} min</span>
      </div>
      <div class="grid-3" style="margin-top:8px; font-size:12px;">
        <div><span class="muted">Plays</span><br/><strong>${Number(info.plays).toLocaleString()}</strong></div>
        <div><span class="muted">Followers</span><br/><strong>${Number(info.followers).toLocaleString()}</strong></div>
        <div><span class="muted">Earnings</span><br/><strong class="green">${fmtMoney(info.earnings, curr)}</strong></div>
      </div>
    </div>`;
  }).join('');

  document.getElementById('snapshotsBody').innerHTML = (a.timeline || []).slice().reverse().map(sn => `
    <tr>
      <td>${esc(sn.snapshot_date)}</td>
      <td><span class="badge ${sn.language==='hi'?'hi':''}">${esc(sn.language.toUpperCase())}</span></td>
      <td>${Number(sn.plays).toLocaleString()}</td>
      <td>${Number(sn.unique_listeners).toLocaleString()}</td>
      <td>${Number(sn.followers).toLocaleString()}</td>
      <td class="green">${fmtMoney(sn.earnings, sn.currency || curr)}</td>
      <td>${Number(sn.completion_rate)}%</td>
      <td><span class="badge">${esc(sn.source)}</span></td>
    </tr>`).join('') || '<tr><td colspan="8" class="muted">No analytics snapshots yet.</td></tr>';

  // Episodes table
  renderEpisodes();
  renderSpotifyFeed();

  // Stories
  document.getElementById('storiesList').innerHTML = STATE.stories.map(st => `
    <div style="padding:12px 0; border-bottom:1px solid var(--border);">
      <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;">
        <div>
          <span class="badge ${st.language==='hi'?'hi':''}">${st.language==='hi'?'HI':'EN'}</span>
          <strong>${esc(st.title)}</strong>
          <span class="badge">${esc(st.taste_name)}</span>
          <span class="badge ${st.status==='completed'?'ok':''}">${esc(st.status)}</span>
        </div>
        <span class="muted">${st.episode_count}/${st.total_episodes} eps • ${Number(st.total_plays||0).toLocaleString()} plays • ${fmtMoney(st.total_earnings||0, curr)}</span>
      </div>
      <p class="muted" style="margin:5px 0; font-size:12.5px;">${esc(st.logline)}</p>
      ${st.bundle_path ? `<div style="display:flex; gap:14px; align-items:flex-start; margin:10px 0;">
        ${st.bundle_assets?.cover_available ? `<img src="/api/stories/${Number(st.id)}/cover.jpg?v=${Date.now()}" alt="${esc(st.title)} cover" style="width:112px; height:112px; object-fit:cover; border-radius:8px; border:1px solid var(--border);"/>` : '<div class="muted" style="width:112px;height:112px;display:grid;place-items:center;border:1px dashed var(--border);border-radius:8px;">Cover prepared on click</div>'}
        <div style="font-size:12px; line-height:1.55;">
          <strong>Spotify for Authors upload details</strong><br/>
          <b>Title:</b> ${esc(st.upload_metadata?.title || st.title)}<br/>
          <b>Subtitle:</b> ${esc(st.upload_metadata?.subtitle || '')}<br/>
          <b>Series:</b> ${esc(st.upload_metadata?.series_name || STATE.settings.show_title)} · #${Number(st.upload_metadata?.series_number || 1)}<br/>
          <b>Description:</b> ${esc(st.upload_metadata?.description || '')}<br/>
          ${st.upload_metadata?.cover_image_error ? `<div class="hint amber" style="margin:4px 0;">Cover artwork issue: ${esc(st.upload_metadata.cover_image_error)}</div>` : ''}
          <span class="muted">Copy: ${esc(st.upload_metadata?.metadata_source || 'generated when prepared')} · Cover: ${esc(st.upload_metadata?.cover_image_source || 'generated when prepared')}<br/>Files: cover.jpg · ${st.bundle_assets?.audio_count || 0} chapter audio files · ${st.bundle_assets?.supplemental_pdf_available ? `<a href="/api/stories/${Number(st.id)}/supplemental.pdf" target="_blank" rel="noopener noreferrer">supplemental.pdf (optional)</a>` : 'supplemental.pdf generated when prepared'}</span>
        </div>
      </div>
      <div style="font-size:11.5px; color:#86efac;">${STATE.settings.publishing_mode==='spotify_authors'?'Full audiobook bundle ready for upload':'Audiobook Bundle'}: <code>${esc(st.bundle_path)}</code></div>
      <button class="primary" onclick="publishAudiobook(${Number(st.id)})">Prepare Upload Package &amp; Open Spotify for Authors</button>
      <span class="hint">Generates missing metadata/artwork on demand, downloads the complete package, and opens Spotify for Authors. Review files and click Submit &amp; Publish there; Spotify requires that final manual step.</span>` : ''}
      <div style="margin-top:8px;"><button ${st.status === 'completed' ? '' : 'disabled title="Available after all chapters are complete"'} onclick="regenerateAudiobookCover(${Number(st.id)})">${st.bundle_assets?.cover_available ? 'Regenerate Cover Image' : 'Generate Cover Image'}</button>${st.status === 'completed' ? '' : ' <span class="hint">Available after all chapters are complete.</span>'}</div>
      <button class="danger" onclick="deleteStory(${Number(st.id)})">Delete Entire Story</button>
    </div>`).join('') || '<p class="muted">No stories yet.</p>';

  // Weekly reviews
  document.getElementById('reviewsList').innerHTML = STATE.weekly_reviews.map(rv => `
    <div style="padding:12px 0; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; flex-wrap:wrap; gap:10px; align-items:center;">
      <div>
        <strong>Week ${esc(rv.week_key)}</strong>
        <span class="badge ${rv.reviewed?'ok':'warn'}">${rv.reviewed?'Reviewed':'Pending Review'}</span>
        <div class="muted" style="font-size:12px; margin-top:4px;">
          ${rv.summary.episodes_published} ep(s) (EN:${rv.summary.episodes_en||0} / HI:${rv.summary.episodes_hi||0}) &bull; ${rv.summary.total_minutes} min &bull; ${rv.summary.stories_completed} completed &bull; ${rv.summary.error_count} error(s)
        </div>
      </div>
      <div style="display:flex; gap:8px;">
        <a href="/reports/${encodeURIComponent(rv.html_path.split('/').pop())}" target="_blank"><button>Open Report</button></a>
        ${rv.reviewed ? '' : `<button class="primary" onclick="markReviewed('${esc(rv.week_key)}')">Mark Reviewed</button>`}
      </div>
    </div>`).join('') || '<p class="muted">No weekly reviews yet.</p>';

  // Settings form population (only on first load so edits aren't clobbered)
  const cfg = STATE.settings;
  document.getElementById('sEnabled').checked = !!cfg.spotify_enabled;
  document.getElementById('sShowId').value = cfg.spotify_show_id || '';
  document.getElementById('sShowIdHi').value = cfg.spotify_show_id_hi || '';
  document.getElementById('sMarket').value = cfg.spotify_market || 'IN';
  document.getElementById('sLangMode').value = cfg.language_mode || 'both';
  document.getElementById('sTtsProvider').value = cfg.tts_provider || 'macos_say';
  document.getElementById('sVoiceEn').value = cfg.default_voice || 'Rishi';
  document.getElementById('sVoiceHi').value = cfg.default_hindi_voice || 'Lekha';
  document.getElementById('sLlmProvider').value = cfg.llm_provider || 'mock';
  document.getElementById('sImageProvider').value = cfg.image_provider || 'cloudflare';
  document.getElementById('sDailyTime').value = cfg.daily_time || '08:00';
  document.getElementById('sEpsPerStory').value = cfg.episodes_per_story || 7;
  document.getElementById('sCurrency').value = cfg.currency || 'INR';
  document.getElementById('sPubMode').value = cfg.publishing_mode || 'local';
  document.getElementById('sBaseUrl').value = cfg.base_url || '';
  document.getElementById('sPubDir').value = cfg.publish_dir || '';
  document.getElementById('sS3Bucket').value = cfg.s3_bucket || '';
  document.getElementById('sS3Prefix').value = cfg.s3_prefix || 'podcast';
  document.getElementById('sS3Region').value = cfg.s3_region || 'auto';
  document.getElementById('sS3Endpoint').value = cfg.s3_endpoint_url || '';
  setBadge('secSpId', cfg.secrets.SPOTIFY_CLIENT_ID);
  setBadge('secSpSec', cfg.secrets.SPOTIFY_CLIENT_SECRET);
  setBadge('secGem', cfg.secrets.GEMINI_API_KEY);
  setBadge('secOai', cfg.secrets.OPENAI_API_KEY);
  setBadge('secCfAccount', cfg.secrets.CLOUDFLARE_ACCOUNT_ID);
  setBadge('secCfToken', cfg.secrets.CLOUDFLARE_API_TOKEN);
  setBadge('secEl', cfg.secrets.ELEVENLABS_API_KEY);
  setBadge('secElVoice', cfg.secrets.ELEVENLABS_DEFAULT_VOICE_ID);
  setBadge('secS3Id', cfg.secrets.S3_ACCESS_KEY_ID);
  setBadge('secS3Secret', cfg.secrets.S3_SECRET_ACCESS_KEY);

  // RSS feeds
  const feeds = STATE.rss_feeds || [];
  document.getElementById('rssFeedsList').innerHTML = feeds.map(f => `
    <div style="margin-bottom:14px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <strong>${esc(f.label)}</strong>
        <span class="badge ${f.valid?'ok':'warn'}">${f.valid ? 'VALID (' + f.item_count + ' eps)' : 'ISSUES'}</span>
      </div>
      <div class="url-box"><span>${esc(f.url)}</span>
        <button onclick="navigator.clipboard.writeText('${esc(f.url)}'); toast('Copied RSS URL!')">Copy</button>
        <a href="${esc(f.path)}" target="_blank"><button>Open XML</button></a>
      </div>
    </div>`).join('');
}

function setEpFilter(lang) {
  EP_FILTER = lang;
  renderEpisodes();
}
function renderEpisodes() {
  const eps = (STATE.episodes || []).filter(e => EP_FILTER === 'all' || e.language === EP_FILTER);
  document.getElementById('episodesBody').innerHTML = eps.map(ep => {
    const idx = STATE.episodes.indexOf(ep);
    const lBadge = ep.language === 'hi' ? '<span class="badge hi">HI</span>' : '<span class="badge">EN</span>';
    const spotifyLink = ep.spotify_episode_id
      ? `<br/><a href="https://open.spotify.com/episode/${encodeURIComponent(ep.spotify_episode_id)}" target="_blank" rel="noopener noreferrer">Open on Spotify</a>`
      : '';
    return `<tr>
      <td>${ep.global_episode_number}</td>
      <td>${lBadge}</td>
      <td>${esc(ep.publish_date)}</td>
      <td><strong>${esc(ep.story_title)}</strong><br/><span class="muted">${ep.language==='hi'?'कड़ी':'Ep'} ${ep.episode_number}/${ep.total_episodes}: ${esc(ep.title)}</span></td>
      <td><strong>${fmtDur(ep.duration_seconds)}</strong><br/><span class="muted" style="font-size:11px;">${esc(ep.voice_used)} (${esc(ep.tts_provider)})</span></td>
      <td><audio controls preload="none" src="/audio/${encodeURIComponent(ep.audio_filename)}"></audio></td>
      <td>${episodeStatusBadge(ep.publish_status, STATE.settings.publishing_mode)}${spotifyLink}</td>
      <td style="min-width:170px;">
        ${STATE.settings.publishing_mode === 'spotify_authors' ? '' : `<button class="primary" onclick="publishEpisode(${Number(ep.id)})">Post / Sync</button>`}
        <button onclick="showScript(${idx})">Read</button>
        <button onclick="regenerateEpisode(${Number(ep.id)})">Regenerate</button>
        <button class="danger" onclick="deleteEpisode(${Number(ep.id)}, ${Number(ep.episode_number)})">Delete</button>
      </td>
    </tr>`;
  }).join('') || '<tr><td colspan="8" class="muted">No episodes for this filter yet.</td></tr>';
}

function spotifyCatalogEpisodeCount() {
  if (!SPOTIFY_LIVE?.checked) return Number(STATE?.stats?.synced_episodes || 0);
  return Object.values(SPOTIFY_LIVE.shows || {}).reduce(
    (total, show) => total + Number(show.total_spotify_episodes || 0), 0
  );
}

async function regenerateEpisode(episodeId) {
  if (!confirm('Regenerate this episode script and audio? It will keep the episode number and feed identity. Spotify may not replace audio it already ingested.')) return;
  try {
    await api('/api/episodes/regenerate', 'POST', { episode_id: episodeId });
    toast('Episode regenerated and feed refreshed.');
    await loadState();
  } catch (e) { toast('Regeneration failed: ' + e.message); }
}

async function publishEpisode(episodeId) {
  if (!confirm('Sync this episode and the updated RSS feed to your configured publishing host now? Spotify will ingest it later; this does not upload directly to Spotify.')) return;
  try {
    const result = await api('/api/episodes/publish', 'POST', { episode_id: episodeId });
    if (result.publish?.mode === 'local') {
      toast('Feed refreshed locally only. Configure GitHub Pages or S3/R2 for public Spotify ingestion.');
    } else {
      toast('Episode and RSS feed synced to your host. Spotify will ingest it on its next feed check.');
    }
    await loadState();
  } catch (e) { toast('Episode publishing failed: ' + e.message); }
}

async function deleteEpisode(episodeId, episodeNumber) {
  if (!confirm(`Delete episode ${episodeNumber} and every later episode in its story? This keeps chapter numbering and continuity valid. Local audio/bundle and RSS will be updated, but previously copied host audio and Spotify items may remain.`)) return;
  try {
    const result = await api('/api/episodes/delete', 'POST', { episode_id: episodeId });
    toast(`Deleted ${result.deleted_episodes} episode(s); RSS feed refreshed.${result.publish_error ? ' Host sync failed: ' + result.publish_error : ''}`);
    await loadState();
  } catch (e) { toast('Episode deletion failed: ' + e.message); }
}

async function deleteStory(storyId) {
  if (!confirm('Permanently delete this complete story and all its episodes, local audio, and audiobook bundle? The RSS feed will be updated, but copied host audio and Spotify items may remain.')) return;
  try {
    const result = await api('/api/stories/delete', 'POST', { story_id: storyId });
    toast(`Deleted story and ${result.deleted_episodes} episode(s); RSS feed refreshed.${result.publish_error ? ' Host sync failed: ' + result.publish_error : ''}`);
    await loadState();
  } catch (e) { toast('Story deletion failed: ' + e.message); }
}

async function publishAudiobook(storyId) {
  const portal = window.open('https://authors.spotify.com/dash', '_blank', 'noopener');
  toast('Preparing the Spotify upload files. Cover image generation can take up to a few minutes…');
  try {
    const story = (STATE?.stories || []).find(item => Number(item.id) === Number(storyId));
    const retryOpenAICover = !['openai-gpt-image-2.5-sunburst', 'cloudflare-flux-1-schnell'].includes(story?.upload_metadata?.cover_image_source);
    const prepared = await api('/api/stories/prepare-authors-package', 'POST', {
      story_id: storyId,
      retry_gpt_cover: retryOpenAICover,
    });
    const download = document.createElement('a');
    download.href = prepared.download_url;
    download.download = '';
    document.body.appendChild(download);
    download.click();
    download.remove();
    await loadState();
    const coverNotice = prepared.cover_image_error
      ? ' Cover image generation failed: ' + prepared.cover_image_error
      : '';
    toast((portal
      ? 'Upload package downloaded. Complete the upload and click Submit & Publish in Spotify for Authors.'
      : 'Package downloaded. Open authors.spotify.com and complete the upload there.') + coverNotice);
  } catch (e) {
    if (portal) portal.close();
    toast('Could not prepare audiobook package: ' + e.message);
  }
}

async function regenerateAudiobookCover(storyId) {
  if (!confirm('Generate a new cover image with the selected provider? The current cover will be replaced in the audiobook package.')) return;
  toast('Generating a new cover image. This can take up to a few minutes…');
  try {
    const prepared = await api('/api/stories/prepare-authors-package', 'POST', {
      story_id: storyId,
      retry_gpt_cover: true,
    });
    await loadState();
    toast(prepared.cover_image_error
      ? 'Cover regeneration failed: ' + prepared.cover_image_error
      : 'New cover image generated and saved to the audiobook package.');
  } catch (e) {
    toast('Could not regenerate cover image: ' + e.message);
  }
}

function episodeStatusBadge(status, publishingMode) {
  if (publishingMode === 'spotify_authors') {
    return `<span class="badge ${status === 'synced' ? 'warn' : ''}">${status === 'synced' ? 'Previously published as podcast' : 'Internal audiobook chapter'}</span>`;
  }
  const states = {
    generated: ['Pending publish', 'warn'],
    rss_published: [publishingMode === 'local' ? 'Feed ready (local)' : 'Feed published · awaiting Spotify', 'warn'],
    synced: ['Visible in Spotify', 'ok'],
  };
  const [label, cls] = states[status] || [status || 'Unknown', ''];
  return `<span class="badge ${cls}" title="Internal status: ${esc(status)}">${esc(label)}</span>`;
}

function renderSpotifyFeed() {
  const body = document.getElementById('spotifyFeedBody');
  const updated = document.getElementById('spotifyFeedUpdated');
  if (!SPOTIFY_LIVE) return;
  if (SPOTIFY_LIVE.error || !SPOTIFY_LIVE.checked) {
    body.textContent = SPOTIFY_LIVE.error || SPOTIFY_LIVE.reason || 'Spotify catalog is not configured.';
    updated.textContent = SPOTIFY_LIVE.checked_at ? `Last attempt: ${new Date(SPOTIFY_LIVE.checked_at).toLocaleString()}` : 'Not refreshed yet.';
    return;
  }
  updated.textContent = `Last checked: ${new Date(SPOTIFY_LIVE.checked_at).toLocaleString()} · Matched ${SPOTIFY_LIVE.matched_new} new local episode(s)`;
  const shows = Object.entries(SPOTIFY_LIVE.shows || {});
  body.innerHTML = shows.map(([lang, show]) => {
    const episodes = (show.episodes || []).slice(0, 12);
    const items = episodes.map(ep => `<li style="padding:5px 0;">
      ${ep.url ? `<a href="${esc(ep.url)}" target="_blank" rel="noopener noreferrer">${esc(ep.name)}</a>` : esc(ep.name)}
      <span class="muted">${esc(ep.release_date || '')}</span>
    </li>`).join('');
    return `<div style="padding:11px 0; border-top:1px solid var(--border);">
      <strong>${lang === 'hi' ? 'Hindi' : 'English'}:</strong>
      ${show.url ? `<a href="${esc(show.url)}" target="_blank" rel="noopener noreferrer">${esc(show.show_name)}</a>` : esc(show.show_name)}
      <span class="badge ok">${Number(show.total_spotify_episodes || 0)} catalog episodes</span>
      <ol style="margin:8px 0 0 18px;">${items || '<li class="muted">No catalog episodes returned.</li>'}</ol>
    </div>`;
  }).join('') || '<p class="muted">No Spotify shows configured.</p>';
}

function showScript(idx) {
  const ep = STATE.episodes[idx];
  document.getElementById('scriptDrawer').style.display = 'block';
  document.getElementById('scriptTitle').textContent = `${ep.story_title} — Ep ${ep.episode_number}/${ep.total_episodes}: ${ep.title}`;
  document.getElementById('scriptContent').textContent = ep.script_text;
}
async function setStatus(status) {
  await api('/api/control', 'POST', { status });
  toast(`Automation status set to: ${status}`);
  loadState();
}
async function runNextEpisode(lang) {
  toast(`Generating next ${lang ? lang.toUpperCase() : 'EN+HI'} episode(s) with real spoken voice...`);
  try {
    const res = await api('/api/run-once', 'POST', { force: true, language: lang });
    toast(res.message);
    loadState();
  } catch (e) { toast('Error: ' + e.message); }
}
async function generateReview() {
  const res = await api('/api/review', 'POST', {});
  toast(`Weekly review generated: ${res.week_key}`);
  loadState();
}
async function markReviewed(weekKey) {
  await api('/api/review/ack', 'POST', { week_key: weekKey, notes: 'Reviewed via dashboard' });
  toast(`Marked ${weekKey} as reviewed`);
  loadState();
}
async function submitIdea(ev) {
  ev.preventDefault();
  await api('/api/ideas', 'POST', {
    language: document.getElementById('ideaLang').value,
    title: document.getElementById('ideaTitle').value.trim(),
    taste_id: document.getElementById('ideaTaste').value,
    premise: document.getElementById('ideaPremise').value.trim(),
  });
  ev.target.reset();
  toast('Queued story idea!');
  loadState();
}
async function submitMetrics(ev) {
  ev.preventDefault();
  await api('/api/analytics/snapshot', 'POST', {
    snapshot_date: document.getElementById('mDate').value,
    language: document.getElementById('mLang').value,
    plays: Number(document.getElementById('mPlays').value || 0),
    unique_listeners: Number(document.getElementById('mListeners').value || 0),
    followers: Number(document.getElementById('mFollowers').value || 0),
    earnings: Number(document.getElementById('mEarnings').value || 0),
    completion_rate: Number(document.getElementById('mComp').value || 0),
    notes: document.getElementById('mNotes').value.trim(),
    source: 'manual',
  });
  toast('Saved analytics snapshot!');
  loadState();
}
async function importCsv() {
  const csvText = document.getElementById('csvImportText').value.trim();
  if (!csvText) return toast('Paste CSV rows first.');
  try {
    const res = await api('/api/analytics/import-csv', 'POST', { csv: csvText });
    document.getElementById('csvImportText').value = '';
    toast(`Imported ${res.imported} metrics row(s)!`);
    loadState();
  } catch (e) { toast('CSV error: ' + e.message); }
}
async function saveSettings(ev) {
  ev.preventDefault();
  const payload = {
    spotify_enabled: document.getElementById('sEnabled').checked,
    spotify_show_id: document.getElementById('sShowId').value.trim(),
    spotify_show_id_hi: document.getElementById('sShowIdHi').value.trim(),
    spotify_market: document.getElementById('sMarket').value.trim() || 'IN',
    language_mode: document.getElementById('sLangMode').value,
    tts_provider: document.getElementById('sTtsProvider').value,
    default_voice: document.getElementById('sVoiceEn').value.trim() || 'Rishi',
    default_hindi_voice: document.getElementById('sVoiceHi').value.trim() || 'Lekha',
    llm_provider: document.getElementById('sLlmProvider').value,
    image_provider: document.getElementById('sImageProvider').value,
    daily_time: document.getElementById('sDailyTime').value.trim() || '08:00',
    episodes_per_story: Number(document.getElementById('sEpsPerStory').value || 7),
    currency: document.getElementById('sCurrency').value,
    publishing_mode: document.getElementById('sPubMode').value,
    base_url: document.getElementById('sBaseUrl').value.trim(),
    publish_dir: document.getElementById('sPubDir').value.trim(),
    s3_bucket: document.getElementById('sS3Bucket').value.trim(),
    s3_prefix: document.getElementById('sS3Prefix').value.trim() || 'podcast',
    s3_region: document.getElementById('sS3Region').value.trim() || 'auto',
    s3_endpoint_url: document.getElementById('sS3Endpoint').value.trim(),
    env: {},
  };
  const spId = document.getElementById('envSpotifyId').value.trim();
  const spSec = document.getElementById('envSpotifySecret').value.trim();
  const gem = document.getElementById('envGemini').value.trim();
  const oai = document.getElementById('envOpenai').value.trim();
  const cfAccount = document.getElementById('envCloudflareAccount').value.trim();
  const cfToken = document.getElementById('envCloudflareToken').value.trim();
  const el = document.getElementById('envEleven').value.trim();
  const elVoiceId = document.getElementById('envElevenVoiceId').value.trim();
  const s3AccessKey = document.getElementById('envS3AccessKey').value.trim();
  const s3SecretKey = document.getElementById('envS3SecretKey').value.trim();
  if (spId) payload.env.SPOTIFY_CLIENT_ID = spId;
  if (spSec) payload.env.SPOTIFY_CLIENT_SECRET = spSec;
  if (gem) payload.env.GEMINI_API_KEY = gem;
  if (oai) payload.env.OPENAI_API_KEY = oai;
  if (cfAccount) payload.env.CLOUDFLARE_ACCOUNT_ID = cfAccount;
  if (cfToken) payload.env.CLOUDFLARE_API_TOKEN = cfToken;
  if (el) payload.env.ELEVENLABS_API_KEY = el;
  if (elVoiceId) payload.env.ELEVENLABS_DEFAULT_VOICE_ID = elVoiceId;
  if (s3AccessKey) payload.env.S3_ACCESS_KEY_ID = s3AccessKey;
  if (s3SecretKey) payload.env.S3_SECRET_ACCESS_KEY = s3SecretKey;
  try {
    await api('/api/settings', 'POST', payload);
    ['envSpotifyId','envSpotifySecret','envGemini','envOpenai','envCloudflareAccount','envCloudflareToken','envEleven','envElevenVoiceId','envS3AccessKey','envS3SecretKey'].forEach(id => document.getElementById(id).value = '');
    toast('Saved settings to config.toml and secrets to .env!');
    loadState();
  } catch (e) { toast('Save failed: ' + e.message); }
}
async function testSpotify() {
  const out = document.getElementById('spotifyTestOut');
  out.textContent = 'Testing Spotify Web API connection...';
  try {
    const res = await api('/api/spotify/test', 'POST', {});
    out.textContent = 'Connected! Shows: ' + JSON.stringify(res.shows);
    toast('Spotify API connected!');
  } catch (e) {
    out.textContent = 'Error: ' + e.message;
    toast('Spotify test failed: ' + e.message);
  }
}

async function refreshSpotifyFeed() {
  const button = document.getElementById('spotifyRefreshButton');
  button.disabled = true;
  button.textContent = 'Refreshing…';
  try {
    SPOTIFY_LIVE = await api('/api/spotify/sync', 'POST', {});
    await loadState();
    renderSpotifyFeed();
  } catch (e) {
    SPOTIFY_LIVE = { checked: false, error: e.message, checked_at: new Date().toISOString() };
    renderSpotifyFeed();
    toast('Spotify refresh failed: ' + e.message);
  } finally {
    button.disabled = false;
    button.textContent = 'Refresh from Spotify';
  }
}

loadState().then(() => {
  if (STATE?.settings?.spotify_enabled && STATE?.settings?.publishing_mode !== 'spotify_authors') refreshSpotifyFeed();
});
setInterval(() => {
  if (!document.hidden && STATE?.settings?.spotify_enabled && STATE?.settings?.publishing_mode !== 'spotify_authors') refreshSpotifyFeed();
}, 5 * 60 * 1000);
</script>
</body>
</html>
"""


def make_handler(cfg: StudioConfig, db: StudioDB):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_file(self, path: Path) -> None:
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", _guess_mime(path))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path

            if path in ("/", "/index.html"):
                data = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            if path.startswith("/api/stories/") and path.endswith(("/cover.jpg", "/supplemental.pdf")):
                story_id_text, _, asset_name = path.removeprefix("/api/stories/").partition("/")
                allowed_assets = {"cover.jpg", "supplemental.pdf"}
                if not story_id_text.isdigit() or asset_name not in allowed_assets:
                    return self._send_json({"error": "Invalid story asset request."}, 400)
                story = db.get_story(int(story_id_text))
                if not story or not story.get("bundle_path"):
                    return self._send_json({"error": "A completed audiobook bundle was not found for this story."}, 404)
                bundle_root = cfg.audiobooks_dir.resolve()
                bundle_dir = Path(str(story["bundle_path"])).expanduser().resolve()
                if bundle_dir.parent != bundle_root:
                    return self._send_json({"error": "The audiobook bundle path is invalid."}, 404)
                target = _safe_file(bundle_dir, asset_name)
                return self._send_file(target) if target else self._send_json({"error": "The requested bundle asset was not found."}, 404)

            if path.startswith("/api/stories/") and path.endswith("/authors-package.zip"):
                story_id_text = path.removeprefix("/api/stories/").removesuffix("/authors-package.zip")
                if not story_id_text.isdigit():
                    return self._send_json({"error": "Invalid story ID."}, 400)
                story = db.get_story(int(story_id_text))
                if not story or not story.get("bundle_path"):
                    return self._send_json({"error": "A completed audiobook bundle was not found for this story."}, 404)
                bundle_root = cfg.audiobooks_dir.resolve()
                bundle_dir = Path(str(story["bundle_path"])).expanduser().resolve()
                if bundle_dir.parent != bundle_root or not bundle_dir.is_dir():
                    return self._send_json({"error": "The audiobook bundle path is invalid or missing."}, 404)
                required = ("cover.jpg", "metadata.json", "supplemental.pdf")
                if any(not (bundle_dir / name).is_file() for name in required):
                  return self._send_json({"error": "Prepare this audiobook package from its dashboard card before downloading."}, 409)

                archive_buffer = io.BytesIO()
                with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for file in bundle_dir.rglob("*"):
                        if file.is_file():
                            archive.write(file, Path(bundle_dir.name) / file.relative_to(bundle_dir))
                archive_bytes = archive_buffer.getvalue()
                filename = f"{story.get('slug', 'audiobook')}-spotify-authors.zip"
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(len(archive_bytes)))
                self.end_headers()
                self.wfile.write(archive_bytes)
                return

            if path == "/api/state":
                authors_only = str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors"
                if authors_only:
                    rss_feeds = []
                    rss_state = {"url": "", "valid": False, "disabled": True}
                else:
                    build_rss_feed(cfg, db)
                    rss_feeds = [
                        {"label": "Combined Feed (EN + HI)", "path": "/feed/rss.xml", "url": f"{cfg.base_url}/feed/rss.xml", **validate_rss_feed(cfg.rss_path)},
                        {"label": "English Show Feed", "path": "/feed/rss-en.xml", "url": f"{cfg.base_url}/feed/rss-en.xml", **validate_rss_feed(cfg.rss_path_en)},
                        {"label": "Hindi Show Feed (हिंदी)", "path": "/feed/rss-hi.xml", "url": f"{cfg.base_url}/feed/rss-hi.xml", **validate_rss_feed(cfg.rss_path_hi)},
                    ]
                    rss_state = {"url": f"{cfg.base_url}/feed/rss.xml", **validate_rss_feed(cfg.rss_path)}
                story_cards = db.list_stories(limit=50)
                for story_card in story_cards:
                    story_card["upload_metadata"] = {}
                    story_card["bundle_assets"] = {
                        "audio_count": 0,
                        "cover_available": False,
                        "supplemental_pdf_available": False,
                    }
                    raw_bundle = str(story_card.get("bundle_path", ""))
                    if not raw_bundle:
                        continue
                    bundle_root = cfg.audiobooks_dir.resolve()
                    bundle_dir = Path(raw_bundle).expanduser().resolve()
                    if bundle_dir.parent != bundle_root or not bundle_dir.is_dir():
                        continue
                    story_card["bundle_assets"]["cover_available"] = (bundle_dir / "cover.jpg").is_file()
                    story_card["bundle_assets"]["supplemental_pdf_available"] = (bundle_dir / "supplemental.pdf").is_file()
                    metadata_file = bundle_dir / "metadata.json"
                    if metadata_file.is_file():
                        try:
                            bundle_metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
                            story_card["upload_metadata"] = {
                                key: bundle_metadata.get(key, "")
                              for key in (
                                "title", "subtitle", "series_name", "series_number", "description",
                                  "metadata_source", "cover_image_source", "cover_image_error",
                              )
                            }
                        except (OSError, json.JSONDecodeError):
                            pass
                    chapters_dir = bundle_dir / "chapters"
                    if chapters_dir.is_dir():
                        story_card["bundle_assets"]["audio_count"] = sum(
                            1 for item in chapters_dir.iterdir() if item.is_file()
                        )
                self._send_json(
                    {
                        "stats": db.stats(currency=cfg.currency),
                        "analytics": db.analytics_summary(currency=cfg.currency),
                        "settings": {
                            "show_title": cfg.show.get("title", "Audiobook Studio"),
                            "currency": cfg.currency,
                            "language_mode": cfg.language_mode,
                            "llm_provider": cfg.story.get("provider", "mock"),
                            "image_provider": cfg.raw.get("images", {}).get("provider", "cloudflare"),
                            "tts_provider": cfg.tts.get("provider", "macos_say"),
                            "default_voice": cfg.tts.get("default_voice", "Rishi"),
                            "default_hindi_voice": cfg.tts.get("default_hindi_voice", "Lekha"),
                            "daily_time": cfg.schedule.get("daily_time", "08:00"),
                            "episodes_per_story": cfg.episodes_per_story,
                            "publishing_mode": cfg.publishing.get("mode", "local"),
                            "base_url": cfg.base_url,
                            "publish_dir": cfg.publishing.get("publish_dir", ""),
                            "s3_bucket": cfg.publishing.get("s3_bucket", ""),
                            "s3_prefix": cfg.publishing.get("s3_prefix", "podcast"),
                            "s3_region": cfg.publishing.get("s3_region", "auto"),
                            "s3_endpoint_url": cfg.publishing.get("s3_endpoint_url", ""),
                            "spotify_enabled": bool(cfg.spotify.get("enabled", False)),
                            "spotify_show_id": cfg.spotify.get("show_id", ""),
                            "spotify_show_id_hi": cfg.spotify.get("show_id_hi", ""),
                            "spotify_market": cfg.spotify.get("market", "IN"),
                            "secrets": {
                                "SPOTIFY_CLIENT_ID": _secret_status("SPOTIFY_CLIENT_ID"),
                                "SPOTIFY_CLIENT_SECRET": _secret_status("SPOTIFY_CLIENT_SECRET"),
                                "GEMINI_API_KEY": _secret_status("GEMINI_API_KEY"),
                                "OPENAI_API_KEY": _secret_status("OPENAI_API_KEY"),
                                "CLOUDFLARE_ACCOUNT_ID": _secret_status("CLOUDFLARE_ACCOUNT_ID"),
                                "CLOUDFLARE_API_TOKEN": _secret_status("CLOUDFLARE_API_TOKEN"),
                                "ELEVENLABS_API_KEY": _secret_status("ELEVENLABS_API_KEY"),
                                "ELEVENLABS_DEFAULT_VOICE_ID": _secret_status("ELEVENLABS_DEFAULT_VOICE_ID"),
                                "S3_ACCESS_KEY_ID": _secret_status("S3_ACCESS_KEY_ID"),
                                "S3_SECRET_ACCESS_KEY": _secret_status("S3_SECRET_ACCESS_KEY"),
                            },
                        },
                        "tastes": [{"id": t.id, "name": t.name, "mood": t.mood} for t in cfg.tastes],
                        "active_stories": db.list_active_stories(),
                        "stories": story_cards,
                        "episodes": db.list_episodes(limit=150),
                        "queued_ideas": db.list_queued_ideas(),
                        "weekly_reviews": db.list_weekly_reviews(limit=20),
                        "runs": db.list_runs(limit=30),
                        "rss": rss_state,
                        "rss_feeds": rss_feeds,
                    }
                )
                return

            if path.startswith("/audio/"):
                target = _safe_file(cfg.audio_dir, path.removeprefix("/audio/"))
                return self._send_file(target) if target else self._send_json({"error": "Not found"}, 404)

            if path.startswith("/feed/"):
                if str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors":
                    return self._send_json({"error": "RSS feeds are disabled in Spotify for Authors audiobook-only mode."}, 404)
                build_rss_feed(cfg, db)
                target = _safe_file(cfg.feed_dir, path.removeprefix("/feed/"))
                return self._send_file(target) if target else self._send_json({"error": "Not found"}, 404)

            if path.startswith("/reports/"):
                target = _safe_file(cfg.reports_dir, path.removeprefix("/reports/"))
                return self._send_file(target) if target else self._send_json({"error": "Not found"}, 404)

            self._send_json({"error": "Not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                body = self._read_json()

                if path == "/api/control":
                    status = str(body.get("status", ""))
                    db.set_automation_status(status)
                    return self._send_json({"ok": True, "status": status})

                if path == "/api/run-once":
                    lang = body.get("language") or None
                    res = run_daily_cycle(cfg, db, force=bool(body.get("force", True)), language=lang, run_type="manual")
                    return self._send_json({"ok": True, "message": res["message"], "ran": res["ran"]})

                if path == "/api/episodes/regenerate":
                    episode_id = int(body.get("episode_id", 0))
                    result = regenerate_episode(cfg, db, episode_id)
                    return self._send_json({"ok": True, **result})

                if path == "/api/episodes/publish":
                  if str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors":
                    return self._send_json({"error": "Audiobook-only mode does not publish individual chapters."}, 400)
                  episode_id = int(body.get("episode_id", 0))
                  result = publish_episode_now(cfg, db, episode_id)
                  return self._send_json({"ok": True, **result})

                if path == "/api/episodes/delete":
                    episode_id = int(body.get("episode_id", 0))
                    episode = db.get_episode(episode_id)
                    if not episode:
                        return self._send_json({"error": "Episode not found."}, 404)
                    story_id = int(episode["story_id"])
                    story = db.get_story(story_id)
                    removed = db.delete_episode_and_following(episode_id)
                    for item in removed:
                        _remove_episode_audio(cfg, str(item.get("audio_filename", "")))
                    if story:
                        _remove_story_bundle(cfg, str(story.get("bundle_path", "")))
                    db.refresh_story_after_episode_delete(story_id)
                    if str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors":
                        publishing = {"mode": "spotify_authors", "synced": False}
                        publish_error = ""
                    else:
                        build_rss_feed(cfg, db)
                        try:
                            publishing = sync_published_feed(cfg)
                            publish_error = ""
                        except Exception as exc:
                            publishing = {"synced": False}
                            publish_error = str(exc)
                    db.log_run(
                        "delete_episode", "success",
                        f"Deleted episode {episode['episode_number']} and {len(removed) - 1} later episode(s) from '{episode['story_title']}'.",
                        {"episode_id": episode_id, "deleted_episodes": len(removed)},
                    )
                    return self._send_json({
                        "ok": True, "deleted_episodes": len(removed),
                        "publishing": publishing, "publish_error": publish_error,
                    })

                if path == "/api/stories/prepare-authors-package":
                    story_id = int(body.get("story_id", 0))
                    story = db.get_story(story_id)
                    if not story:
                        return self._send_json({"error": "Story not found."}, 404)
                    if str(story.get("status", "")) != "completed":
                        return self._send_json({"error": "Finish all chapters before preparing the full audiobook upload package."}, 409)
                    bundle_path = str(story.get("bundle_path", ""))
                    bundle_dir = Path(bundle_path).expanduser().resolve() if bundle_path else Path()
                    if not bundle_path or bundle_dir.parent != cfg.audiobooks_dir.resolve():
                        return self._send_json({"error": "The completed audiobook bundle path is missing or invalid."}, 404)
                    try:
                      existing_metadata = json.loads((bundle_dir / "metadata.json").read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                      existing_metadata = {}
                    required_fields = {"title", "subtitle", "series_name", "series_number", "description", "cover_image"}
                    package_ready = (
                        required_fields.issubset(existing_metadata)
                        and all((bundle_dir / name).is_file() for name in ("cover.jpg", "supplemental.pdf"))
                    )
                    if not package_ready:
                      bundle_dir = bundle_story_as_audiobook(
                        cfg,
                        db,
                        story_id,
                            force_cover_art=bool(body.get("retry_gpt_cover", False)),
                      )
                    elif bool(body.get("retry_gpt_cover", False)):
                      bundle_dir = bundle_story_as_audiobook(cfg, db, story_id, force_cover_art=True)
                    final_metadata = json.loads((bundle_dir / "metadata.json").read_text(encoding="utf-8"))
                    db.log_run(
                        "prepare_authors_package", "success",
                        f"Prepared Spotify for Authors upload package for '{story['title']}'.",
                        {"story_id": story_id, "bundle_path": str(bundle_dir)},
                    )
                    return self._send_json({
                        "ok": True,
                        "download_url": f"/api/stories/{story_id}/authors-package.zip",
                        "bundle_path": str(bundle_dir),
                        "cover_image_source": final_metadata.get("cover_image_source", ""),
                        "cover_image_error": final_metadata.get("cover_image_error", ""),
                    })

                if path == "/api/stories/delete":
                    story_id = int(body.get("story_id", 0))
                    story = db.get_story(story_id)
                    if not story:
                        return self._send_json({"error": "Story not found."}, 404)
                    episodes = db.list_episodes(story_id=story_id)
                    for episode in episodes:
                        _remove_episode_audio(cfg, str(episode.get("audio_filename", "")))
                    _remove_story_bundle(cfg, str(story.get("bundle_path", "")))
                    db.delete_story(story_id)
                    if str(cfg.publishing.get("mode", "local")).lower() == "spotify_authors":
                      publishing = {"mode": "spotify_authors", "synced": False}
                      publish_error = ""
                    else:
                      build_rss_feed(cfg, db)
                      try:
                        publishing = sync_published_feed(cfg)
                        publish_error = ""
                      except Exception as exc:
                        publishing = {"synced": False}
                        publish_error = str(exc)
                    db.log_run(
                        "delete_story", "success",
                        f"Deleted story '{story['title']}' and {len(episodes)} episode(s).",
                        {"story_id": story_id, "deleted_episodes": len(episodes)},
                    )
                    return self._send_json({
                        "ok": True, "deleted_episodes": len(episodes),
                        "publishing": publishing, "publish_error": publish_error,
                    })

                if path == "/api/review":
                    res = generate_weekly_review(cfg, db, notify=bool(body.get("notify", False)))
                    return self._send_json({"ok": True, "week_key": res["review"]["week_key"], "html_path": res["html_path"]})

                if path == "/api/review/ack":
                    db.mark_weekly_review_done(str(body.get("week_key", "")), str(body.get("notes", "")))
                    return self._send_json({"ok": True})

                if path == "/api/ideas":
                    title = str(body.get("title", "")).strip()
                    premise = str(body.get("premise", "")).strip()
                    if not title or not premise:
                        return self._send_json({"error": "Title and premise are required."}, 400)
                    idea_id = db.add_queued_idea(
                        title=title,
                        taste_id=str(body.get("taste_id", cfg.tastes[0].id)),
                        premise=premise,
                        language=str(body.get("language", "en")),
                    )
                    return self._send_json({"ok": True, "id": idea_id})

                if path == "/api/analytics/snapshot":
                    snap_id = db.add_analytics_snapshot(
                        snapshot_date=str(body.get("snapshot_date") or date.today().isoformat()),
                        language=str(body.get("language", "all")),
                        plays=int(body.get("plays", 0)),
                        unique_listeners=int(body.get("unique_listeners", 0)),
                        followers=int(body.get("followers", 0)),
                        earnings=float(body.get("earnings", 0.0)),
                        currency=str(body.get("currency", cfg.currency)),
                        completion_rate=float(body.get("completion_rate", 0.0)),
                        source=str(body.get("source", "manual")),
                        notes=str(body.get("notes", "")),
                    )
                    return self._send_json({"ok": True, "id": snap_id})

                if path == "/api/analytics/import-csv":
                    raw_csv = str(body.get("csv", "")).strip()
                    reader = csv.DictReader(io.StringIO(raw_csv))
                    imported = 0
                    for row in reader:
                        if not row:
                            continue
                        d = (row.get("date") or row.get("snapshot_date") or date.today().isoformat()).strip()
                        db.add_analytics_snapshot(
                            snapshot_date=d,
                            language=(row.get("language") or "all").strip().lower(),
                            plays=int(float(row.get("plays") or row.get("views") or 0)),
                            unique_listeners=int(float(row.get("unique_listeners") or row.get("listeners") or 0)),
                            followers=int(float(row.get("followers") or 0)),
                            earnings=float(row.get("earnings") or row.get("revenue") or 0.0),
                            currency=(row.get("currency") or cfg.currency).strip().upper(),
                            completion_rate=float(row.get("completion_rate") or 0.0),
                            source="csv_import",
                            notes=(row.get("notes") or "").strip(),
                        )
                        imported += 1
                    return self._send_json({"ok": True, "imported": imported})

                if path == "/api/settings":
                    section_updates: dict[str, dict[str, Any]] = {
                        "spotify": {
                            "enabled": bool(body.get("spotify_enabled", False)),
                            "show_id": str(body.get("spotify_show_id", "")).strip(),
                            "show_id_hi": str(body.get("spotify_show_id_hi", "")).strip(),
                            "market": str(body.get("spotify_market", "IN")).strip() or "IN",
                        },
                        "languages": {
                            "mode": str(body.get("language_mode", "both")),
                        },
                        "tts": {
                            "provider": str(body.get("tts_provider", "macos_say")),
                            "default_voice": str(body.get("default_voice", "Rishi")),
                            "default_hindi_voice": str(body.get("default_hindi_voice", "Lekha")),
                        },
                        "story": {
                            "provider": str(body.get("llm_provider", "mock")),
                        },
                        "images": {
                            "provider": str(body.get("image_provider", "cloudflare")) if str(body.get("image_provider", "cloudflare")) in ("cloudflare", "openai") else "cloudflare",
                        },
                        "schedule": {
                            "daily_time": str(body.get("daily_time", "08:00")),
                            "episodes_per_story": max(2, int(body.get("episodes_per_story", 7))),
                        },
                        "show": {
                            "currency": str(body.get("currency", "INR")).upper(),
                        },
                        "publishing": {
                            "mode": str(body.get("publishing_mode", "local")),
                            "publish_dir": str(body.get("publish_dir", "")).strip(),
                            "s3_bucket": str(body.get("s3_bucket", "")).strip(),
                            "s3_prefix": str(body.get("s3_prefix", "podcast")).strip().strip("/"),
                            "s3_region": str(body.get("s3_region", "auto")).strip() or "auto",
                            "s3_endpoint_url": str(body.get("s3_endpoint_url", "")).strip().rstrip("/"),
                        },
                    }
                    base_url = str(body.get("base_url", "")).strip()
                    if base_url:
                        section_updates["show"]["base_url"] = base_url
                    update_config_toml(cfg.config_path, section_updates)

                    env_updates = body.get("env") or {}
                    allowed_keys = {
                        "SPOTIFY_CLIENT_ID",
                        "SPOTIFY_CLIENT_SECRET",
                        "GEMINI_API_KEY",
                        "OPENAI_API_KEY",
                        "CLOUDFLARE_ACCOUNT_ID",
                        "CLOUDFLARE_API_TOKEN",
                        "ANTHROPIC_API_KEY",
                        "ELEVENLABS_API_KEY",
                        "ELEVENLABS_DEFAULT_VOICE_ID",
                        "S3_ACCESS_KEY_ID",
                        "S3_SECRET_ACCESS_KEY",
                    }
                    clean_env = {k: str(v).strip() for k, v in env_updates.items() if k in allowed_keys and str(v).strip()}
                    if clean_env:
                        save_dotenv_values(cfg.env_path, clean_env)

                    cfg.reload()
                    return self._send_json({"ok": True})

                if path == "/api/spotify/test":
                    sp = SpotifyClient(cfg)
                    return self._send_json(sp.test_connection())

                if path == "/api/spotify/sync":
                    result = SpotifyClient(cfg).sync_live_status(db)
                    result["checked_at"] = datetime.now(timezone.utc).isoformat()
                    return self._send_json(result)

                return self._send_json({"error": "Not found"}, 404)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 500)

    return DashboardHandler


def serve_dashboard(cfg: StudioConfig, db: StudioDB, *, host: str = "127.0.0.1", port: int = 8787) -> None:
    if str(cfg.publishing.get("mode", "local")).lower() != "spotify_authors":
        build_rss_feed(cfg, db)
    server = ThreadingHTTPServer((host, port), make_handler(cfg, db))
    print(f"[dashboard] Running at http://{host}:{port}")
    print(f"[dashboard] Combined RSS: http://{host}:{port}/feed/rss.xml")
    print(f"[dashboard] English RSS:  http://{host}:{port}/feed/rss-en.xml")
    print(f"[dashboard] Hindi RSS:    http://{host}:{port}/feed/rss-hi.xml")
    print("[dashboard] Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] Stopped cleanly.")
    finally:
        server.server_close()
