# Spotify Audiobook Studio — Automated Daily Serialized Story System

An end-to-end automated system that writes, narrates, publishes, and manages daily serialized audiobook stories for Spotify — linking each daily episode to the previous one, wrapping up each story arc in **7 episodes**, packaging completed stories as **Spotify for Authors** audiobook bundles, rotating across listener **tastes/genres**, automatically launching a brand-new story title on Day 8, and generating a **weekly review report** so you only need to check in once a week.

Runs continuously in the background until you explicitly pause or stop it.

---

## Important Note on How Spotify Publishing Works

Spotify supports direct audiobook publishing through the **Spotify for Authors website**, but this app has no supported upload API for submitting a book automatically. Podcast episodes are a separate Spotify for Creators/RSS workflow.

1. **Daily Serialized Episodes (100% Automated via RSS):**
   - You register your public `rss.xml` URL **once** in [Spotify for Creators](https://creators.spotify.com).
   - Every day, this agent generates the next linked episode, synthesizes the audio, updates `rss.xml`, and pushes it to your host (`github_pages` or `s3`/Cloudflare R2).
   - In the dashboard, **Post / Sync** immediately rebuilds the RSS feed and syncs that episode's audio to your configured host. Spotify publishes it after its next feed crawl; this is not a direct Spotify upload.
   - Automatic mode is already supported: start the daemon and it generates and syncs episodes at `[schedule].daily_time`. Spotify then crawls the updated feed. A public host is required; `local` mode is for testing only.
2. **Full Standalone Audiobooks (Spotify for Authors):**
   - When the final chapter wraps up a story arc, the system exports an upload package in `output/audiobooks/<story_slug>/`: LLM-prepared title/subtitle/series/description and cover-art brief in `metadata.json`, a square 3000×3000 `cover.jpg` (generated with Cloudflare Workers AI FLUX.1 schnell by default, or OpenAI GPT Image when selected; otherwise a local fallback with the reason recorded), supported chapter audio (M4A is converted to WAV on macOS), an optional `supplemental.pdf` chapter guide, manuscript, CSV, and checklist. Hindi PDFs embed a Devanagari font and use HarfBuzz shaping. The dashboard shows metadata, cover provenance, and any image generation error on each completed book card.
   - In Settings & Spotify, select **Cloudflare Workers AI** and enter your Cloudflare Account ID and API token. Create the token from Cloudflare's Workers AI page using **Use REST API**; a custom token needs **Workers AI Read** permission. See [Cloudflare's REST API setup](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) and [pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/). Workers AI currently includes 10,000 free neurons per day. Then click **Regenerate Cover Image** on a completed story. The story-text provider in `[story].provider` is configured separately.
   - In dashboard Settings → Publishing Mode, choose **Spotify for Authors — full audiobooks only**. The app keeps chapter audio local, does not publish chapters as a podcast/RSS feed, and bundles the complete story when its final chapter is generated. The completed story card’s **Publish in Spotify for Authors** button downloads a ZIP of that bundle and opens the Authors portal. Review the files, upload them, and click **Submit & Publish** in Spotify; the app cannot submit the book through an API.
3. **Mandatory AI / Digital Voice Disclosure (Built In):**
   - Spotify permits digital-voice narration (e.g., ElevenLabs, OpenAI TTS, Edge TTS) with disclosure. This system automatically prepends the disclosure notice in RSS episode descriptions and includes `"digital_voice_narration": true` in audiobook metadata.
4. **Live Spotify Monitoring (Optional):**
   - Connect your Spotify Developer `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` + `show_id` to refresh the public Spotify show/episode catalog in the dashboard and match episodes that Spotify has ingested.
   - The dashboard labels episodes as pending, feed-published/awaiting Spotify, or visible in Spotify. Catalog visibility is refreshed on demand and every five minutes while the dashboard is open.
   - Spotify's public Web API does not provide creator earnings, audience follower/following totals, or episode stream analytics. Import those metrics from Spotify for Creators / Spotify for Authors using the dashboard's CSV or manual snapshot controls.
   - Dashboard episode controls can regenerate or delete an episode; deletion also removes later chapters in that story to preserve numbering. Story cards can delete a complete story and its local bundle. Regeneration/deletion updates the local RSS feed, but cannot remove media already copied to a remote host or items Spotify has already ingested.

---

## Quick Start

The core uses Python 3.11+; install the project in a virtual environment so the required `certifi` CA bundle is available for verified Spotify HTTPS connections.

```bash
# 1. Create an environment and install the project dependencies
python3 -m venv .venv
.venv/bin/python -m pip install -e .

# 2. Initialize folders, database, and initial RSS feed
.venv/bin/python -m studio init

# 3. Simulate 8 days right now (verifies Ep 1→7 continuity, finale bundling, & Day 8 new story!)
.venv/bin/python -m studio simulate --days 8

# 4. Validate the generated Spotify RSS feed and create a weekly review
.venv/bin/python -m studio validate-rss
.venv/bin/python -m studio review

# 5. Open the local Web Control & Weekly Review Dashboard
.venv/bin/python -m studio dashboard
# Then visit http://127.0.0.1:8787
```

---

## Going Live (Daily Fully Automated Spotify Publishing)

### 1. Add your API keys
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
```
Fill in **one** LLM key (`GEMINI_API_KEY`, `OPENAI_API_KEY`, or `ANTHROPIC_API_KEY`), plus optionally `CLOUDFLARE_ACCOUNT_ID` / `CLOUDFLARE_API_TOKEN` for free daily cover generation, `ELEVENLABS_API_KEY` (if using ElevenLabs TTS), and `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` (for live Spotify sync verification).

### 2. Update `config.toml`
- **`[story]`**: set `provider = "gemini"` (or `"openai"` / `"anthropic"`).
- **`[tts]`**: pick your voice engine:
  - `"edge_tts"` — free neural MP3 voices (install with `pip install edge-tts`)
  - `"elevenlabs"` — studio-grade MP3 voices (Spotify partner)
  - `"openai"` — OpenAI TTS MP3 voices
  - `"macos_say"` — free offline built-in macOS voice (`.m4a`)
  - `"demo_wav"` — tiny offline chime for testing
- **`[publishing]`**:
   - `"spotify_authors"`: generate story chapters locally and create a full audiobook bundle at the story finale for manual upload in Spotify for Authors; no podcast RSS/audio hosting occurs.
  - `"github_pages"` (free, zero infra!): point `publish_dir` to a cloned GitHub Pages repo and set `[show].base_url = "https://<username>.github.io/<repo>"`. Each daily run copies `feed/` + `audio/`, commits, and pushes automatically.
   - `"s3"` (AWS S3 or Cloudflare R2): install the optional extra with `.venv/bin/python -m pip install -e ".[s3]"`. Configure the bucket, prefix, region, endpoint, and public HTTPS base URL in Settings & Spotify (or `[publishing]` / `[show]` in `config.toml`); access keys are stored in `.env` with file permissions `0600`. For R2, set its S3 endpoint and use a public HTTPS custom domain. For AWS, use a public HTTPS bucket/CDN URL and the bucket's AWS region.
  - `"local"`: serves locally from `python3 -m studio dashboard` for testing.
- **Automatic release timing**: in podcast hosting modes, `[schedule].daily_time` generates and syncs a podcast episode. In `spotify_authors` mode, the daemon generates story chapters at that time, but the complete audiobook is only ready after the final chapter; upload the bundle manually in Spotify for Authors.
- After changing storage credentials while the automation daemon is running, restart the daemon/LaunchAgent so it reloads `.env`. The feed URL must serve both `/feed/rss.xml` and `/audio/...` over public HTTPS; if you use a prefix such as `podcast`, include it at the end of `[show].base_url`.
- **`[[tastes]]`**: add, remove, or adjust weights/voices for any genre or audience taste.

### 3. Register your RSS feed on Spotify (One Time Only)
1. Go to [Spotify for Creators](https://creators.spotify.com).
2. Choose **Add / Import existing show via RSS**.
3. Paste `https://<your-public-host>/feed/rss.xml`.
4. Confirm ownership once. From that moment on, every daily episode goes live automatically!

### 4. Start Continuous Daily Automation (Runs Until You Stop It)

**Option A — macOS Background Agent (survives reboots):**
```bash
chmod +x scripts/install_launchd.sh scripts/uninstall_launchd.sh
./scripts/install_launchd.sh
```

**Option B — Foreground daemon:**
```bash
python3 -m studio daemon
```

### 5. Control Anytime (CLI or Web Dashboard)
```bash
python3 -m studio status     # Check agent status, active story, RSS & stats
python3 -m studio pause      # Temporarily pause daily generation
python3 -m studio resume     # Resume automatic daily generation
python3 -m studio stop       # Cleanly stop the automation daemon
./scripts/uninstall_launchd.sh  # Remove macOS LaunchAgent
```

---

## Weekly Review Workflow

Every Sunday at `20:00` (configurable in `config.toml`), the studio automatically generates:
- `reports/weekly_YYYY-Www.md`
- `reports/weekly_YYYY-Www.html`
- Optional push notification via **Discord/Slack webhook**, **Telegram bot**, or **SMTP email**

During your weekly check-in:
1. Open `python3 -m studio dashboard` (or read the emailed/messaged digest).
2. Skim the week's episode titles, listen to samples right in the browser, and check RSS/Spotify sync health.
3. Queue any custom upcoming story ideas/titles under **Overview → Queue a Custom Story Idea**.
4. Mark the week as reviewed and, when a story is complete, upload its bundle from `output/audiobooks/<story_slug>/` to Spotify for Authors.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
