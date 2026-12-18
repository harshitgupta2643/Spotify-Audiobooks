"""Hosting & publishing sync adapters (local, GitHub Pages via git push, or S3/Cloudflare R2)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from studio.config import StudioConfig


def sync_published_feed(cfg: StudioConfig, new_audio_path: Path | None = None) -> dict[str, Any]:
    """Push updated RSS feed + audio file to the configured public hosting target."""
    mode = str(cfg.publishing.get("mode", "local")).lower()

    if mode == "local":
        return {
            "mode": "local",
            "synced": True,
            "rss_url": f"{cfg.base_url}/feed/rss.xml",
            "note": "Served locally. For live Spotify auto-ingestion, switch publishing.mode to 'github_pages' or 's3'.",
        }

    if mode == "github_pages":
        return _sync_github_pages(cfg)

    if mode == "s3":
        return _sync_s3(cfg, new_audio_path)

    raise ValueError(f"Unsupported publishing.mode: {mode!r}")


def _sync_github_pages(cfg: StudioConfig) -> dict[str, Any]:
    publish_dir_raw = str(cfg.publishing.get("publish_dir", "")).strip()
    if not publish_dir_raw:
        raise RuntimeError("Set [publishing].publish_dir in config.toml for github_pages mode.")
    publish_dir = Path(publish_dir_raw).expanduser().resolve()
    if not publish_dir.exists():
        raise RuntimeError(f"publish_dir does not exist: {publish_dir}")

    # Copy feed and audio folders into the GitHub Pages repository
    for sub in ("feed", "audio"):
        src = cfg.output_dir / sub
        dst = publish_dir / sub
        dst.mkdir(parents=True, exist_ok=True)
        if src.exists():
            for file in src.iterdir():
                if file.is_file():
                    shutil.copy2(file, dst / file.name)

    remote = str(cfg.publishing.get("git_remote", "origin"))
    branch = str(cfg.publishing.get("git_branch", "main"))

    subprocess.run(["git", "-C", str(publish_dir), "add", "feed", "audio"], check=True)
    status = subprocess.run(
        ["git", "-C", str(publish_dir), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    )
    if not status.stdout.strip():
        return {"mode": "github_pages", "synced": True, "pushed": False, "note": "No changes to push."}

    subprocess.run(
        ["git", "-C", str(publish_dir), "commit", "-m", "chore: publish daily audiobook episode"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(publish_dir), "push", remote, branch],
        check=True,
        capture_output=True,
        text=True,
    )
    return {
        "mode": "github_pages",
        "synced": True,
        "pushed": True,
        "rss_url": f"{cfg.base_url}/feed/rss.xml",
    }


def _sync_s3(cfg: StudioConfig, new_audio_path: Path | None) -> dict[str, Any]:
    try:
        import boto3  # type: ignore
    except ImportError as exc:
        raise RuntimeError("boto3 is not installed. Run `pip install boto3` to enable S3/R2 publishing.") from exc

    bucket = str(cfg.publishing.get("s3_bucket", "")).strip()
    prefix = str(cfg.publishing.get("s3_prefix", "podcast")).strip().strip("/")
    region = str(cfg.publishing.get("s3_region", "auto")).strip()
    endpoint = (
        os.environ.get("S3_ENDPOINT_URL", "").strip()
        or str(cfg.publishing.get("s3_endpoint_url", "")).strip()
        or None
    )
    if not bucket:
        raise RuntimeError("Set [publishing].s3_bucket in config.toml for S3/R2 mode.")
    if not cfg.base_url.lower().startswith("https://"):
        raise RuntimeError("Set [show].base_url to a public HTTPS URL before enabling S3/R2 publishing.")

    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=os.environ.get("S3_ACCESS_KEY_ID"),
        aws_secret_access_key=os.environ.get("S3_SECRET_ACCESS_KEY"),
    )

    uploaded: list[str] = []
    # Upload audio file if supplied
    if new_audio_path and new_audio_path.exists():
        key = f"{prefix}/audio/{new_audio_path.name}" if prefix else f"audio/{new_audio_path.name}"
        content_type = "audio/mpeg" if new_audio_path.suffix == ".mp3" else "audio/mp4" if new_audio_path.suffix == ".m4a" else "audio/wav"
        client.upload_file(str(new_audio_path), bucket, key, ExtraArgs={"ContentType": content_type})
        uploaded.append(key)

    # Upload feed files (rss.xml + cover)
    for file in cfg.feed_dir.iterdir():
        if file.is_file():
            key = f"{prefix}/feed/{file.name}" if prefix else f"feed/{file.name}"
            ctype = "application/rss+xml" if file.suffix == ".xml" else "image/svg+xml" if file.suffix == ".svg" else "application/octet-stream"
            client.upload_file(str(file), bucket, key, ExtraArgs={"ContentType": ctype})
            uploaded.append(key)

    return {
        "mode": "s3",
        "synced": True,
        "uploaded_keys": uploaded,
        "rss_url": f"{cfg.base_url}/feed/rss.xml",
    }
