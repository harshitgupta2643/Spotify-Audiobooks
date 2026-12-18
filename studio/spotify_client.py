"""Spotify Web API client for account verification, show metadata, and live episode sync."""

from __future__ import annotations

import base64
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from studio.config import StudioConfig
from studio.db import StudioDB

try:
    import certifi
except ImportError:  # Keep the standard-library CA store as a fallback.
    certifi = None


class SpotifyClient:
    def __init__(self, cfg: StudioConfig):
        self.cfg = cfg
        self.enabled = bool(cfg.spotify.get("enabled", False))
        self.show_id = str(cfg.spotify.get("show_id", "")).strip()
        self.show_id_hi = str(cfg.spotify.get("show_id_hi", "")).strip()
        self.market = str(cfg.spotify.get("market", "IN")).strip()
        self.client_id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
        self.client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
        self._access_token: str | None = None

    @staticmethod
    def _ssl_context() -> ssl.SSLContext:
        """Use a maintained CA bundle where available, without disabling TLS checks."""
        cafile = certifi.where() if certifi is not None else None
        return ssl.create_default_context(cafile=cafile)

    @property
    def has_credentials(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and (self.show_id or self.show_id_hi) and self.has_credentials)

    def authenticate(self) -> str:
        if not self.has_credentials:
            raise RuntimeError("Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in Settings & Spotify tab (saved to .env).")
        creds = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode("utf-8")).decode("ascii")
        data = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode("utf-8")
        req = urllib.request.Request(
            "https://accounts.spotify.com/api/token",
            data=data,
            headers={"Authorization": f"Basic {creds}", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30, context=self._ssl_context()) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Spotify OAuth HTTP {exc.code}: {body[:300]}") from exc
        self._access_token = str(payload["access_token"])
        return self._access_token

    def _get_json(self, url: str) -> dict[str, Any]:
        token = self._access_token or self.authenticate()
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30, context=self._ssl_context()) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Spotify API HTTP {exc.code}: {body[:300]}") from exc

    def fetch_show(self, show_id: str | None = None) -> dict[str, Any]:
        sid = (show_id or self.show_id).strip()
        if not sid:
            raise RuntimeError("Spotify Show ID is empty.")
        url = f"https://api.spotify.com/v1/shows/{sid}?market={urllib.parse.quote(self.market)}"
        return self._get_json(url)

    def fetch_show_episodes(
        self, show_id: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[dict[str, Any]]:
        sid = (show_id or self.show_id).strip()
        if not sid:
            raise RuntimeError("Spotify Show ID is empty.")
        url = (
            f"https://api.spotify.com/v1/shows/{sid}/episodes"
            f"?market={urllib.parse.quote(self.market)}"
            f"&limit={min(50, max(1, limit))}&offset={max(0, offset)}"
        )
        return list(self._get_json(url).get("items", []))

    def test_connection(self) -> dict[str, Any]:
        """Verify credentials and fetch metadata for English & Hindi shows if provided."""
        self.authenticate()
        result: dict[str, Any] = {"ok": True, "auth": "verified", "shows": {}}
        for label, sid in (("en", self.show_id), ("hi", self.show_id_hi)):
            if not sid:
                continue
            info = self.fetch_show(sid)
            result["shows"][label] = {
                "id": sid,
                "name": info.get("name", ""),
                "publisher": info.get("publisher", ""),
                "total_episodes": info.get("total_episodes", 0),
                "languages": info.get("languages", []),
                "url": info.get("external_urls", {}).get("spotify", ""),
            }
        return result

    def sync_live_status(self, db: StudioDB) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "checked": False,
                "reason": "Spotify API monitoring disabled or credentials/show_id missing.",
                "matched": 0,
            }
        matched = 0
        shows_checked: dict[str, Any] = {}
        for lang, sid in (("en", self.show_id), ("hi", self.show_id_hi)):
            if not sid:
                continue
            show_info = self.fetch_show(sid)
            remote_eps: list[dict[str, Any]] = []
            total = int(show_info.get("total_episodes", 0) or 0)
            for offset in range(0, min(total or 50, 1000), 50):
                page = self.fetch_show_episodes(sid, limit=50, offset=offset)
                remote_eps.extend(page)
                if len(page) < 50:
                    break
            shows_checked[lang] = {
                "show_name": show_info.get("name", ""),
                "total_spotify_episodes": total or len(remote_eps),
                "url": show_info.get("external_urls", {}).get("spotify", ""),
                "episodes": [
                    {
                        "id": str(item.get("id", "")),
                        "name": str(item.get("name", "")),
                        "release_date": str(item.get("release_date", "")),
                        "url": item.get("external_urls", {}).get("spotify", ""),
                    }
                    for item in remote_eps
                    if item
                ],
            }
            remote_by_name = {
                str(item.get("name", "")).strip().lower(): str(item.get("id", ""))
                for item in remote_eps
                if item
            }
            for local_ep in db.list_episodes(language=lang, limit=1000):
                if local_ep.get("publish_status") == "synced":
                    continue
                short_title = str(local_ep["title"]).strip().lower()
                found_id = next(
                    (rid for rname, rid in remote_by_name.items() if short_title and short_title in rname),
                    "",
                )
                if found_id:
                    db.mark_episode_publish_status(local_ep["id"], "synced", spotify_episode_id=found_id)
                    matched += 1

        return {"checked": True, "shows": shows_checked, "matched_new": matched}
