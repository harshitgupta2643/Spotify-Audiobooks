"""End-to-end automated tests for bilingual Spotify Audiobook Studio."""

from __future__ import annotations

import json
import base64
import io
import os
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from PIL import Image
from studio.audiobook_bundler import (
    _copy_spotify_compatible_audio,
    _generate_openai_cover_art,
    bundle_story_as_audiobook,
    generate_spotify_upload_metadata,
)
from studio.config import load_config, save_dotenv_values, update_config_toml
from studio.dashboard import make_handler
from studio.db import StudioDB
from studio.pipeline import publish_episode_now, regenerate_episode, run_daily_cycle
from studio.publisher import sync_published_feed
from studio.rss import build_rss_feed, validate_rss_feed
from studio.spotify_client import SpotifyClient
from studio.weekly_review import generate_weekly_review


class TestAudiobookStudio(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg_text = """
[show]
title = "Test Daily Stories"
title_hi = "दैनिक कहानियाँ"
description = "Automated test show"
description_hi = "हिंदी परीक्षण शो"
author = "Tester"
currency = "INR"
base_url = "https://example.com/show"
digital_voice_disclosure = true
digital_voice_notice = "This episode is narrated by a digital voice."
digital_voice_notice_hi = "यह एपिसोड डिजिटल आवाज़ द्वारा सुनाया गया है।"

[languages]
mode = "both"
enabled = ["en", "hi"]

[schedule]
episodes_per_story = 7
one_episode_per_day = true

[story]
provider = "mock"
target_words_per_episode = 200

[tts]
provider = "demo_wav"

[publishing]
mode = "local"

[[tastes]]
id = "scifi_noir"
name = "Sci-Fi Noir"
weight = 1
mood = "Neon mystery"
themes = ["memory trade"]

[[tastes]]
id = "cozy_mystery"
name = "Cozy Mystery"
weight = 1
mood = "Warm intrigue"
themes = ["seaside bookshop"]

[[tastes]]
id = "mythic_fantasy"
name = "Mythological Fantasy"
weight = 1
mood = "Epic folklore"
themes = ["ancient rivers"]
"""
        (self.root / "config.toml").write_text(cfg_text, encoding="utf-8")
        self.cfg = load_config(root_dir=self.root)
        self.db = StudioDB(self.cfg.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bilingual_7_episode_arcs_wrap_bundle_and_rotate(self) -> None:
        start = date(2026, 12, 1)
        for i in range(8):
            day = (start + timedelta(days=i)).isoformat()
            res = run_daily_cycle(self.cfg, self.db, publish_date=day)
            self.assertTrue(res["ran"])
            # Both English & Hindi published every day!
            self.assertEqual(len(res["results"]), 2)
            langs = {r["language"] for r in res["results"]}
            self.assertEqual(langs, {"en", "hi"})

        en_stories = self.db.list_stories(language="en")
        hi_stories = self.db.list_stories(language="hi")
        self.assertEqual(len(en_stories), 2)
        self.assertEqual(len(hi_stories), 2)

        # Older stories completed & bundled; newer stories active
        completed_en = [s for s in en_stories if s["status"] == "completed"][0]
        completed_hi = [s for s in hi_stories if s["status"] == "completed"][0]
        self.assertTrue((Path(completed_en["bundle_path"]) / "metadata.json").exists())
        self.assertTrue((Path(completed_hi["bundle_path"]) / "metadata.json").exists())

        hi_meta = json.loads((Path(completed_hi["bundle_path"]) / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(hi_meta["language"], "hi-IN")
        self.assertTrue(hi_meta["digital_voice_narration"])

        # All 3 RSS feeds valid (combined=16, EN=8, HI=8)
        self.assertEqual(validate_rss_feed(self.cfg.rss_path)["item_count"], 16)
        self.assertEqual(validate_rss_feed(self.cfg.rss_path_en)["item_count"], 8)
        self.assertEqual(validate_rss_feed(self.cfg.rss_path_hi)["item_count"], 8)
        hi_xml = self.cfg.rss_path_hi.read_text(encoding="utf-8")
        self.assertIn("<language>hi-in</language>", hi_xml)
        self.assertIn("डिजिटल आवाज़", hi_xml)

    def test_spotify_authors_mode_only_builds_full_story_bundle(self) -> None:
        update_config_toml(self.cfg.config_path, {"publishing": {"mode": "spotify_authors"}})
        self.cfg.reload()

        with (
            patch("studio.pipeline.sync_published_feed") as sync_feed,
            patch("studio.pipeline.build_rss_feed") as build_feed,
        ):
            runs = [
                run_daily_cycle(
                    self.cfg,
                    self.db,
                    publish_date=(date(2026, 12, 1) + timedelta(days=index)).isoformat(),
                    language="en",
                )
                for index in range(7)
            ]

        sync_feed.assert_not_called()
        build_feed.assert_not_called()
        final_run = runs[-1]
        self.assertIn("COMPLETE AUDIOBOOK BUNDLE READY FOR SPOTIFY FOR AUTHORS", final_run["message"])
        self.assertEqual(final_run["results"][0]["publish"]["mode"], "spotify_authors")
        self.assertEqual(final_run["results"][0]["rss_path"], "")
        bundle_path = Path(final_run["bundle_path"])
        self.assertTrue((bundle_path / "metadata.json").exists())
        self.assertTrue((bundle_path / "chapters.csv").exists())
        self.assertTrue((bundle_path / "supplemental.pdf").exists())
        self.assertTrue((bundle_path / "supplemental.pdf").read_bytes().startswith(b"%PDF"))
        metadata = json.loads((bundle_path / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["title"], self.db.get_story(int(final_run["story_id"]))["title"])
        self.assertTrue(metadata["subtitle"])
        self.assertTrue(metadata["series_name"])
        self.assertEqual(metadata["series_number"], 1)
        self.assertTrue(metadata["description"])
        self.assertLessEqual(len(metadata["description"]), 2000)
        self.assertEqual(metadata["cover_image"], "cover.jpg")
        with Image.open(bundle_path / "cover.jpg") as cover:
            self.assertEqual(cover.format, "JPEG")
            self.assertEqual(cover.size, (3000, 3000))
        pdf_bytes = (bundle_path / "supplemental.pdf").read_bytes()
        self.assertIn(b"/FontFile2", pdf_bytes)
        self.assertIn(b"/ToUnicode", pdf_bytes)
        self.assertEqual(len(list((bundle_path / "chapters").glob("chapter_*"))), 7)
        bundle_story_as_audiobook(self.cfg, self.db, int(final_run["story_id"]))
        self.assertEqual(len(list((bundle_path / "chapters").glob("chapter_*"))), 7)

        story_id = int(final_run["story_id"])
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.cfg, self.db))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Simulate a pre-upgrade completed bundle; dashboard state should rebuild its missing upload assets.
            (bundle_path / "cover.jpg").unlink()
            (bundle_path / "supplemental.pdf").unlink()
            prepare_request = Request(
                f"http://127.0.0.1:{server.server_port}/api/stories/prepare-authors-package",
                data=json.dumps({"story_id": story_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(prepare_request) as response:
                prepared = json.loads(response.read())
            self.assertEqual(prepared["download_url"], f"/api/stories/{story_id}/authors-package.zip")
            self.assertTrue((bundle_path / "cover.jpg").exists())
            self.assertTrue((bundle_path / "supplemental.pdf").exists())
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/state") as response:
                migrated_state = json.loads(response.read())
            self.assertTrue(migrated_state["rss"]["disabled"])
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/stories/{story_id}/authors-package.zip") as response:
                archive_bytes = response.read()
                self.assertEqual(response.headers.get_content_type(), "application/zip")
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
                names = archive.namelist()
            self.assertIn(f"{bundle_path.name}/metadata.json", names)
            self.assertIn(f"{bundle_path.name}/cover.jpg", names)
            self.assertIn(f"{bundle_path.name}/supplemental.pdf", names)
            final_chapter = next((bundle_path / "chapters").glob("chapter_07.*"))
            self.assertIn(f"{bundle_path.name}/chapters/{final_chapter.name}", names)
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/state") as response:
                state = json.loads(response.read())
            card = next(item for item in state["stories"] if int(item["id"]) == story_id)
            self.assertEqual(card["upload_metadata"]["title"], metadata["title"])
            self.assertEqual(card["bundle_assets"]["audio_count"], 7)
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/stories/{story_id}/cover.jpg") as response:
                self.assertEqual(response.headers.get_content_type(), "image/jpeg")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_idempotency_and_pause_stop(self) -> None:
        day = "2026-12-10"
        first = run_daily_cycle(self.cfg, self.db, publish_date=day)
        self.assertTrue(first["ran"])
        dup = run_daily_cycle(self.cfg, self.db, publish_date=day)
        self.assertFalse(dup["ran"])
        self.assertEqual(dup["reason"], "already_published_today")

        self.db.set_automation_status("paused")
        self.assertEqual(run_daily_cycle(self.cfg, self.db, publish_date="2026-12-11")["reason"], "paused")
        self.db.set_automation_status("stopped")
        self.assertEqual(run_daily_cycle(self.cfg, self.db, publish_date="2026-12-12")["reason"], "stopped")
        self.db.set_automation_status("running")
        self.assertTrue(run_daily_cycle(self.cfg, self.db, publish_date="2026-12-12")["ran"])

    def test_analytics_earnings_and_settings_persistence(self) -> None:
        self.db.add_analytics_snapshot(
            snapshot_date="2026-12-18",
            language="en",
            plays=1200,
            unique_listeners=600,
            followers=250,
            earnings=950.5,
            currency="INR",
            completion_rate=69.5,
            source="manual",
        )
        self.db.add_analytics_snapshot(
            snapshot_date="2026-12-18",
            language="hi",
            plays=1800,
            unique_listeners=950,
            followers=400,
            earnings=1420.25,
            currency="INR",
            completion_rate=74.0,
            source="csv_import",
        )
        summary = self.db.analytics_summary(currency="INR")
        self.assertEqual(summary["total_plays"], 3000)
        self.assertEqual(summary["followers"], 650)
        self.assertAlmostEqual(summary["total_earnings"], 2370.75, places=2)
        self.assertEqual(summary["by_language"]["en"]["plays"], 1200)
        self.assertEqual(summary["by_language"]["hi"]["plays"], 1800)

        # Config + .env saving roundtrip
        update_config_toml(self.cfg.config_path, {"spotify": {"enabled": True, "show_id": "abc123"}})
        save_dotenv_values(self.cfg.env_path, {"SPOTIFY_CLIENT_ID": "cid_test"})
        self.cfg.reload()
        self.assertTrue(self.cfg.spotify["enabled"])
        self.assertEqual(self.cfg.spotify["show_id"], "abc123")
        self.assertIn("SPOTIFY_CLIENT_ID=cid_test", self.cfg.env_path.read_text(encoding="utf-8"))

        # Weekly review includes bilingual + earnings data
        rev = generate_weekly_review(self.cfg, self.db, days=7, notify=False)
        self.assertEqual(rev["summary"]["total_plays"], 3000)
        self.assertEqual(rev["summary"]["followers"], 650)
        self.assertAlmostEqual(rev["summary"]["total_earnings"], 2370.75, places=2)

    def test_spotify_catalog_sync_matches_and_returns_public_episode_data(self) -> None:
        client = SpotifyClient(self.cfg)
        client.enabled = True
        client.show_id = "show-en"
        client.client_id = "client-id"
        client.client_secret = "client-secret"

        class FakeDB:
            marked: list[tuple[int, str, str]] = []

            def list_episodes(self, *, language: str, limit: int) -> list[dict[str, object]]:
                self.requested_limit = limit
                return [{"id": 4, "title": "The First Chapter", "publish_status": "rss_published"}]

            def mark_episode_publish_status(self, episode_id: int, status: str, spotify_episode_id: str = "") -> None:
                self.marked.append((episode_id, status, spotify_episode_id))

        fake_db = FakeDB()
        with (
            patch.object(client, "fetch_show", return_value={
                "name": "Test Show",
                "total_episodes": 1,
                "external_urls": {"spotify": "https://open.spotify.com/show/show-en"},
            }),
            patch.object(client, "fetch_show_episodes", return_value=[{
                "id": "episode-123",
                "name": "The First Chapter — Episode One",
                "release_date": "2026-12-19",
                "external_urls": {"spotify": "https://open.spotify.com/episode/episode-123"},
            }]),
        ):
            result = client.sync_live_status(fake_db)  # type: ignore[arg-type]

        self.assertTrue(result["checked"])
        self.assertEqual(result["matched_new"], 1)
        self.assertEqual(fake_db.marked, [(4, "synced", "episode-123")])
        self.assertEqual(result["shows"]["en"]["episodes"][0]["release_date"], "2026-12-19")
        self.assertEqual(fake_db.requested_limit, 1000)

    def test_regenerate_episode_preserves_episode_identity(self) -> None:
        cycle = run_daily_cycle(self.cfg, self.db, publish_date="2026-12-15", language="en")
        episode = cycle["episode"]
        old_guid = episode["guid"]
        old_number = episode["episode_number"]

        result = regenerate_episode(self.cfg, self.db, int(episode["id"]))
        regenerated = self.db.get_episode(int(episode["id"]))

        self.assertEqual(result["episode_id"], episode["id"])
        self.assertIsNotNone(regenerated)
        assert regenerated is not None
        self.assertEqual(regenerated["guid"], old_guid)
        self.assertEqual(regenerated["episode_number"], old_number)
        self.assertEqual(regenerated["publish_status"], "rss_published")

    def test_manual_publish_syncs_episode_audio_and_feed(self) -> None:
        cycle = run_daily_cycle(self.cfg, self.db, publish_date="2026-12-17", language="en")
        episode = cycle["episode"]
        audio_path = self.cfg.audio_dir / episode["audio_filename"]

        with patch(
            "studio.pipeline.sync_published_feed",
            return_value={"mode": "s3", "synced": True, "rss_url": "https://example.com/feed/rss.xml"},
        ) as sync_feed:
            result = publish_episode_now(self.cfg, self.db, int(episode["id"]))

        sync_feed.assert_called_once_with(self.cfg, new_audio_path=audio_path.resolve())
        self.assertTrue(result["rss_valid"])
        self.assertFalse(result["spotify_upload"])
        self.assertEqual(result["publish"]["mode"], "s3")
        self.assertEqual(self.db.get_episode(int(episode["id"]))["publish_status"], "rss_published")

    def test_dashboard_saves_s3_settings_and_private_credentials(self) -> None:
        payload = {
            "publishing_mode": "s3",
            "publish_dir": "",
            "base_url": "https://media.example.com/podcast",
            "s3_bucket": "studio-audio",
            "s3_prefix": "/podcast/",
            "s3_region": "auto",
            "s3_endpoint_url": "https://account.r2.cloudflarestorage.com/",
            "env": {
                "S3_ACCESS_KEY_ID": "test-access-key",
                "S3_SECRET_ACCESS_KEY": "test-secret-key",
            },
        }

        with patch.dict(os.environ, {"S3_ACCESS_KEY_ID": "", "S3_SECRET_ACCESS_KEY": ""}):
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.cfg, self.db))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                request = Request(
                    f"http://127.0.0.1:{server.server_port}/api/settings",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(json.loads(response.read())["ok"])

                self.cfg.reload()
                self.assertEqual(self.cfg.publishing["mode"], "s3")
                self.assertEqual(self.cfg.publishing["s3_bucket"], "studio-audio")
                self.assertEqual(self.cfg.publishing["s3_prefix"], "podcast")
                self.assertEqual(self.cfg.publishing["s3_endpoint_url"], "https://account.r2.cloudflarestorage.com")
                self.assertEqual(self.cfg.base_url, "https://media.example.com/podcast")
                env_text = self.cfg.env_path.read_text(encoding="utf-8")
                self.assertIn("S3_ACCESS_KEY_ID=test-access-key", env_text)
                self.assertIn("S3_SECRET_ACCESS_KEY=test-secret-key", env_text)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_llm_generates_spotify_listing_copy_and_voice_disclosure(self) -> None:
        update_config_toml(self.cfg.config_path, {"story": {"provider": "gemini"}})
        self.cfg.reload()
        story = {
            "title": "The Lantern River",
            "language": "en",
            "logline": "A mapmaker restores a vanished river and wakes its keeper.",
            "setting": "A mountain valley of copper bells.",
            "characters": [],
            "season_number": 4,
        }
        generated = {
            "subtitle": "A lyrical fantasy audiobook",
            "series_name": "Midnight Chapters: English Stories",
            "description": "A mapmaker follows a river no one remembers.",
            "cover_art_prompt": "A luminous river flowing through a mountain map, literary style.",
        }
        with patch("studio.audiobook_bundler.LLMClient.generate_json", return_value=generated) as llm_call:
            metadata = generate_spotify_upload_metadata(
                self.cfg,
                story,
                [{"episode_number": 1, "title": "The Map", "summary": "The first clue."}],
                self.cfg.taste_by_id("mythic_fantasy"),
            )

        self.assertEqual(metadata["metadata_source"], "gemini")
        self.assertEqual(metadata["title"], story["title"])
        self.assertEqual(metadata["subtitle"], generated["subtitle"])
        self.assertEqual(metadata["series_name"], generated["series_name"])
        self.assertIn(self.cfg.show["digital_voice_notice"], metadata["description"])
        self.assertEqual(metadata["cover_art_prompt"], generated["cover_art_prompt"])
        llm_call.assert_called_once()

    def test_openai_gpt_cover_art_response_is_saved_as_generated_image(self) -> None:
        image_buffer = io.BytesIO()
        Image.new("RGB", (32, 32), color="navy").save(image_buffer, format="JPEG")
        image_b64 = base64.b64encode(image_buffer.getvalue()).decode("ascii")

        class FakeResponse:
            def __enter__(self) -> "FakeResponse":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps({"data": [{"b64_json": image_b64}]}).encode()

        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "fake-openai-key"}),
            patch("studio.audiobook_bundler.urllib.request.urlopen", return_value=FakeResponse()) as api_call,
        ):
            generated, source, error = _generate_openai_cover_art("Illustrate the lost river.")

        self.assertEqual(generated, image_buffer.getvalue())
        self.assertEqual(source, "openai-gpt-image-2.5-sunburst")
        self.assertEqual(error, "")
        self.assertEqual(api_call.call_args.kwargs["timeout"], 300)
        request = api_call.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/images/generations")
        self.assertEqual(request.get_header("Authorization"), "Bearer fake-openai-key")
        self.assertEqual(json.loads(request.data)["model"], "gpt-image-2.5-sunburst")

    def test_openai_image_quota_explains_fallback_reason(self) -> None:
        response_body = json.dumps({"error": {"message": "You exceeded the image generation quota. Check API billing."}}).encode()
        http_error = HTTPError(
            "https://api.openai.com/v1/images/generations", 429, "Quota", {}, io.BytesIO(response_body)
        )
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "fake-openai-key"}),
            patch("studio.audiobook_bundler.urllib.request.urlopen", side_effect=http_error),
        ):
            generated, source, error = _generate_openai_cover_art("Illustrate the lost river.")
        self.assertIsNone(generated)
        self.assertEqual(source, "local_artwork_fallback")
        self.assertIn("GPT Image generation is unavailable", error)
        self.assertIn("OpenAI API billing", error)
        http_error.close()

    def test_missing_openai_image_key_explains_setting(self) -> None:
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            generated, source, error = _generate_openai_cover_art("Illustrate the lost river.")
        self.assertIsNone(generated)
        self.assertEqual(source, "local_artwork_fallback")
        self.assertIn("OPENAI_API_KEY", error)

    def test_audiobook_bundle_converts_m4a_chapter_to_wav_when_converter_exists(self) -> None:
        source = self.root / "chapter.m4a"
        source.write_bytes(b"mock m4a data")
        chapters_dir = self.root / "chapters"
        chapters_dir.mkdir()

        def fake_convert(command: list[str], **_kwargs: object) -> None:
            Path(command[-1]).write_bytes(b"wav audio")

        with (
            patch("studio.audiobook_bundler.shutil.which", return_value="/usr/bin/afconvert"),
            patch("studio.audiobook_bundler.subprocess.run", side_effect=fake_convert),
        ):
            filename, warning = _copy_spotify_compatible_audio(source, chapters_dir, 3)

        self.assertEqual(filename, "chapter_03.wav")
        self.assertEqual(warning, "")
        self.assertEqual((chapters_dir / filename).read_bytes(), b"wav audio")

    def test_dashboard_api_state_works_in_spotify_authors_mode(self) -> None:
        update_config_toml(self.cfg.config_path, {"publishing": {"mode": "spotify_authors"}})
        self.cfg.reload()
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.cfg, self.db))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/state") as response:
                state = json.loads(response.read())
            self.assertEqual(state["settings"]["publishing_mode"], "spotify_authors")
            self.assertEqual(state["rss_feeds"], [])
            self.assertTrue(state["rss"]["disabled"])
            with self.assertRaises(HTTPError) as error:
                urlopen(f"http://127.0.0.1:{server.server_port}/feed/rss.xml")
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_s3_publisher_uses_dashboard_endpoint_and_uploads_feed_audio(self) -> None:
        update_config_toml(
            self.cfg.config_path,
            {
                "show": {"base_url": "https://media.example.com/podcast"},
                "publishing": {
                    "mode": "s3",
                    "s3_bucket": "studio-audio",
                    "s3_prefix": "podcast",
                    "s3_region": "auto",
                    "s3_endpoint_url": "https://account.r2.cloudflarestorage.com",
                },
            },
        )
        self.cfg.reload()
        build_rss_feed(self.cfg, self.db)
        audio_path = self.cfg.audio_dir / "manual-test.mp3"
        audio_path.write_bytes(b"audio")
        uploaded: list[tuple[str, str, str, dict[str, str]]] = []
        client_options: list[dict[str, object]] = []

        class FakeS3Client:
            def upload_file(self, filename: str, bucket: str, key: str, *, ExtraArgs: dict[str, str]) -> None:
                uploaded.append((filename, bucket, key, ExtraArgs))

        def fake_client(service_name: str, **kwargs: object) -> FakeS3Client:
            self.assertEqual(service_name, "s3")
            client_options.append(kwargs)
            return FakeS3Client()

        with (
            patch.dict("sys.modules", {"boto3": SimpleNamespace(client=fake_client)}),
            patch.dict(os.environ, {"S3_ENDPOINT_URL": ""}),
        ):
            result = sync_published_feed(self.cfg, new_audio_path=audio_path)

        self.assertTrue(result["synced"])
        self.assertEqual(client_options[0]["endpoint_url"], "https://account.r2.cloudflarestorage.com")
        self.assertEqual(client_options[0]["region_name"], "auto")
        self.assertIn("podcast/audio/manual-test.mp3", [item[2] for item in uploaded])
        self.assertIn("podcast/feed/rss.xml", [item[2] for item in uploaded])

    def test_deleting_episode_removes_following_chapters_and_reopens_story(self) -> None:
        run_daily_cycle(self.cfg, self.db, publish_date="2026-12-15", language="en")
        run_daily_cycle(self.cfg, self.db, publish_date="2026-12-16", language="en")
        episodes = self.db.list_episodes(language="en")
        story_id = int(episodes[-1]["story_id"])
        first_episode_id = int(episodes[-1]["id"])

        removed = self.db.delete_episode_and_following(first_episode_id)
        self.db.refresh_story_after_episode_delete(story_id)

        self.assertEqual(len(removed), 2)
        self.assertEqual(self.db.list_episodes(story_id=story_id), [])
        self.assertEqual(self.db.get_story(story_id)["status"], "active")


if __name__ == "__main__":
    unittest.main()
