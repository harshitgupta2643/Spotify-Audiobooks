"""Bilingual (English + Hindi) real TTS narration engine.

Providers:
- macos_say:  FREE built-in macOS speech synthesis (real spoken audio in English & Hindi via Lekha!)
- edge_tts:   FREE neural MP3 voices (pip install edge-tts)
- openai:     OpenAI TTS MP3 (OPENAI_API_KEY)
- elevenlabs: ElevenLabs MP3 (ELEVENLABS_API_KEY — Spotify partner)
- demo_wav:   4-second placeholder chord (offline unit tests only)
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import ssl
import struct
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass
from pathlib import Path

import certifi

from studio.config import StudioConfig, TasteProfile


@dataclass
class SynthesisResult:
    audio_path: Path
    audio_filename: str
    mime_type: str
    size_bytes: int
    duration_seconds: int
    voice_used: str
    provider_used: str


def estimate_duration_seconds(text: str, wpm: int = 150) -> int:
    words = len(text.split())
    return max(5, int(round((words / max(80, wpm)) * 60)))


def _probe_audio_duration(path: Path, fallback_text: str, wpm: int = 150) -> int:
    """Measure real audio duration via macOS `afinfo` or `wave`, with word-rate fallback."""
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                return max(1, int(round(wf.getnframes() / float(wf.getframerate()))))
        except Exception:
            pass
    afinfo = shutil.which("afinfo")
    if afinfo and path.exists():
        proc = subprocess.run([afinfo, str(path)], capture_output=True, text=True)
        if proc.returncode == 0:
            m = re.search(r"estimated duration:\s*([0-9.]+)\s*sec", proc.stdout)
            if m:
                return max(1, int(round(float(m.group(1)))))
    return estimate_duration_seconds(fallback_text, wpm=wpm)


def _write_demo_wav(target: Path, duration_seconds: int = 4) -> None:
    sample_rate = 22050
    clamped = min(6, max(2, duration_seconds))
    total_samples = sample_rate * clamped
    freqs = (261.63, 329.63, 392.00)
    with wave.open(str(target), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total_samples):
            t = i / sample_rate
            env = math.sin(math.pi * (i / max(1, total_samples - 1))) ** 0.7
            sample = sum(math.sin(2.0 * math.pi * f * t) for f in freqs) / len(freqs)
            pcm = int(max(-32767, min(32767, sample * env * 9000)))
            frames.extend(struct.pack("<h", pcm))
        wf.writeframes(bytes(frames))


class TTSEngine:
    def __init__(self, cfg: StudioConfig):
        self.cfg = cfg
        self.provider = str(cfg.tts.get("provider", "macos_say")).lower()
        self.default_voice = str(cfg.tts.get("default_voice", "Rishi"))
        self.default_hindi_voice = str(cfg.tts.get("default_hindi_voice", "Lekha"))
        self.rate = int(cfg.tts.get("rate", 165))

    def _select_voice(self, taste: TasteProfile, language: str) -> str:
        is_hi = (language or "en").lower().startswith("hi")
        if is_hi:
            if self.provider == "edge_tts":
                fallback = str(self.cfg.tts.get("default_hindi_edge_voice", "hi-IN-SwaraNeural"))
            elif self.provider == "openai":
                fallback = str(self.cfg.tts.get("default_hindi_openai_voice", "nova"))
            elif self.provider == "elevenlabs":
                fallback = os.environ.get("ELEVENLABS_DEFAULT_VOICE_ID", "")
            else:
                fallback = self.default_hindi_voice
        else:
            fallback = (
                os.environ.get("ELEVENLABS_DEFAULT_VOICE_ID", "")
                if self.provider == "elevenlabs"
                else self.default_voice
            )
        return taste.voice_for_provider(self.provider, language=language, fallback=fallback)

    def synthesize(
        self, *, text: str, output_stem: Path, taste: TasteProfile, language: str = "en"
    ) -> SynthesisResult:
        output_stem.parent.mkdir(parents=True, exist_ok=True)
        voice = self._select_voice(taste, language)

        if self.provider == "elevenlabs":
            return self._elevenlabs(text, output_stem, voice)
        if self.provider == "openai":
            return self._openai(text, output_stem, voice)
        if self.provider == "edge_tts":
            return self._edge_tts(text, output_stem, voice, language)
        if self.provider == "macos_say":
            return self._macos_say(text, output_stem, voice, language)
        return self._demo_wav(text, output_stem, voice or "demo-chime")

    def _demo_wav(self, text: str, output_stem: Path, voice: str) -> SynthesisResult:
        path = output_stem.with_suffix(".wav")
        _write_demo_wav(path, duration_seconds=4)
        return SynthesisResult(
            audio_path=path,
            audio_filename=path.name,
            mime_type="audio/wav",
            size_bytes=path.stat().st_size,
            duration_seconds=4,
            voice_used=voice,
            provider_used="demo_wav",
        )

    def _macos_say(self, text: str, output_stem: Path, voice: str, language: str) -> SynthesisResult:
        say_bin = shutil.which("say")
        if not say_bin:
            raise RuntimeError("macOS 'say' command not found. Switch [tts].provider in Settings.")

        path = output_stem.with_suffix(".m4a")
        selected_voice = voice or ("Lekha" if language.startswith("hi") else "Rishi")

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
            tf.write(text)
            text_file = Path(tf.name)

        try:
            cmd = [
                say_bin,
                "-v",
                selected_voice,
                "-r",
                str(self.rate),
                "--file-format=m4af",
                "--data-format=aac",
                "-o",
                str(path),
                "-f",
                str(text_file),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                # Retry with default Hindi/English voice if chosen voice is unavailable
                fallback = "Lekha" if language.startswith("hi") else "Samantha"
                retry_cmd = [
                    say_bin,
                    "-v",
                    fallback,
                    "-r",
                    str(self.rate),
                    "--file-format=m4af",
                    "--data-format=aac",
                    "-o",
                    str(path),
                    "-f",
                    str(text_file),
                ]
                retry = subprocess.run(retry_cmd, capture_output=True, text=True)
                if retry.returncode != 0:
                    raise RuntimeError(f"macOS say failed: {proc.stderr.strip() or retry.stderr.strip()}")
                selected_voice = fallback
        finally:
            text_file.unlink(missing_ok=True)

        size = path.stat().st_size if path.exists() else 0
        if size < 1024:
            raise RuntimeError(
                f"macOS say generated an empty audio file ({size} bytes). "
                "Make sure you run outside a restricted audio sandbox, or switch TTS provider to edge_tts / openai / elevenlabs."
            )

        duration = _probe_audio_duration(path, text, wpm=self.rate)
        return SynthesisResult(
            audio_path=path,
            audio_filename=path.name,
            mime_type="audio/mp4",
            size_bytes=size,
            duration_seconds=duration,
            voice_used=selected_voice,
            provider_used="macos_say",
        )

    def _edge_tts(self, text: str, output_stem: Path, voice: str, language: str) -> SynthesisResult:
        try:
            import asyncio
            import edge_tts  # type: ignore
        except ImportError as exc:
            raise RuntimeError("edge-tts is not installed. Run `pip install edge-tts`.") from exc

        path = output_stem.with_suffix(".mp3")
        selected_voice = voice or ("hi-IN-SwaraNeural" if language.startswith("hi") else "en-IN-NeerjaNeural")

        async def _run() -> None:
            communicate = edge_tts.Communicate(text=text, voice=selected_voice)
            await communicate.save(str(path))

        asyncio.run(_run())
        return SynthesisResult(
            audio_path=path,
            audio_filename=path.name,
            mime_type="audio/mpeg",
            size_bytes=path.stat().st_size,
            duration_seconds=_probe_audio_duration(path, text, wpm=155),
            voice_used=selected_voice,
            provider_used="edge_tts",
        )

    def _openai(self, text: str, output_stem: Path, voice: str) -> SynthesisResult:
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for OpenAI TTS.")
        model = str(self.cfg.tts.get("openai_tts_model", "gpt-4o-mini-tts"))
        selected_voice = voice or "nova"
        path = output_stem.with_suffix(".mp3")

        payload = {"model": model, "voice": selected_voice, "input": text[:4096], "response_format": "mp3"}
        req = urllib.request.Request(
            "https://api.openai.com/v1/audio/speech",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=180, context=ssl_context) as resp:
                path.write_bytes(resp.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"OpenAI TTS HTTP {exc.code}: {body[:400]}") from exc

        return SynthesisResult(
            audio_path=path,
            audio_filename=path.name,
            mime_type="audio/mpeg",
            size_bytes=path.stat().st_size,
            duration_seconds=_probe_audio_duration(path, text, wpm=150),
            voice_used=selected_voice,
            provider_used="openai",
        )

    def _elevenlabs(self, text: str, output_stem: Path, voice: str) -> SynthesisResult:
        api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
        voice_id = voice or os.environ.get("ELEVENLABS_DEFAULT_VOICE_ID", "").strip()
        if not api_key:
            raise RuntimeError("ELEVENLABS_API_KEY is required for ElevenLabs TTS.")
        if not voice_id:
            raise RuntimeError("Set ELEVENLABS_DEFAULT_VOICE_ID in Settings or .env.")
        model_id = str(self.cfg.tts.get("elevenlabs_model", "eleven_multilingual_v2"))
        path = output_stem.with_suffix(".mp3")

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128"
        payload = {
            "text": text,
            "model_id": model_id,
            "voice_settings": {"stability": 0.55, "similarity_boost": 0.75},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"xi-api-key": api_key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
            method="POST",
        )
        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
            with urllib.request.urlopen(req, timeout=180, context=ssl_context) as resp:
                path.write_bytes(resp.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                details = json.loads(body).get("detail", {})
            except (json.JSONDecodeError, AttributeError):
                details = {}
            if exc.code == 402 and details.get("code") == "paid_plan_required":
                raise RuntimeError(
                    "This ElevenLabs Voice Library voice requires a paid plan for API use. "
                    "Use a Voice Design voice available to your plan, upgrade your ElevenLabs plan, "
                    "or switch TTS provider to Edge TTS or macOS built-in voices."
                ) from exc
            raise RuntimeError(f"ElevenLabs HTTP {exc.code}: {body[:400]}") from exc

        return SynthesisResult(
            audio_path=path,
            audio_filename=path.name,
            mime_type="audio/mpeg",
            size_bytes=path.stat().st_size,
            duration_seconds=_probe_audio_duration(path, text, wpm=150),
            voice_used=voice_id,
            provider_used="elevenlabs",
        )
