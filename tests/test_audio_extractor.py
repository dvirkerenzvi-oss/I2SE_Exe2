"""ffmpeg audio extraction (``clients/audio_extractor.py``) — supports TC-12 (REQ-18).

Unit tests mock ``subprocess.run``; the integration tests run the real (bundled) ffmpeg on
tiny synthetic recordings generated locally — no network access.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from clients.audio_extractor import AudioExtractor
from models.exceptions import MediaProcessingError, UnsupportedMediaError


def _fake_run(chunks: int = 2, returncode: int = 0, stderr: bytes = b""):
    def run(command, **kwargs):
        output_dir = Path(command[-1]).parent
        for i in range(chunks):
            (output_dir / f"audio_{i:03d}.mp3").write_bytes(b"ID3-chunk")
        return SimpleNamespace(returncode=returncode, stderr=stderr, stdout=b"")

    return run


def test_command_extracts_compressed_mono_segments(tmp_path):
    extractor = AudioExtractor(ffmpeg_path="ffmpeg-bin")
    command = extractor.build_command(tmp_path / "lecture.mp4", tmp_path / "out")
    assert command[0] == "ffmpeg-bin"
    assert command[command.index("-i") + 1] == str(tmp_path / "lecture.mp4")
    for flag, value in [("-ac", "1"), ("-ar", "16000"), ("-c:a", "libmp3lame"), ("-b:a", "32k"),
                        ("-f", "segment"), ("-segment_time", "1200")]:
        assert command[command.index(flag) + 1] == value
    assert "-vn" in command
    assert command[-1].endswith("audio_%03d.mp3")


def test_chunks_returned_in_playback_order(tmp_path):
    with patch("clients.audio_extractor.subprocess.run", side_effect=_fake_run(chunks=3)):
        chunks = AudioExtractor(ffmpeg_path="ffmpeg").extract_audio_chunks(tmp_path / "in.mp4", tmp_path / "out")
    assert [c.name for c in chunks] == ["audio_000.mp3", "audio_001.mp3", "audio_002.mp3"]


def test_file_without_audio_track(tmp_path):
    run = _fake_run(chunks=0, returncode=1, stderr=b"Output file #0 does not contain any stream")
    with patch("clients.audio_extractor.subprocess.run", side_effect=run):
        with pytest.raises(UnsupportedMediaError, match="no audio track"):
            AudioExtractor(ffmpeg_path="ffmpeg").extract_audio_chunks(tmp_path / "in.mp4", tmp_path / "out")


def test_undecodable_file(tmp_path):
    run = _fake_run(chunks=0, returncode=1, stderr=b"Invalid data found when processing input")
    with patch("clients.audio_extractor.subprocess.run", side_effect=run):
        with pytest.raises(UnsupportedMediaError, match="could not be decoded"):
            AudioExtractor(ffmpeg_path="ffmpeg").extract_audio_chunks(tmp_path / "in.mp4", tmp_path / "out")


def test_timeout_is_a_processing_error(tmp_path):
    with patch("clients.audio_extractor.subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 1)):
        with pytest.raises(MediaProcessingError, match="too long"):
            AudioExtractor(ffmpeg_path="ffmpeg").extract_audio_chunks(tmp_path / "in.mp4", tmp_path / "out")


def test_ffmpeg_resolution_order(monkeypatch):
    monkeypatch.setenv("FFMPEG_PATH", "/opt/ffmpeg")
    assert AudioExtractor().ffmpeg_executable() == "/opt/ffmpeg"
    assert AudioExtractor(ffmpeg_path="/explicit/ffmpeg").ffmpeg_executable() == "/explicit/ffmpeg"


def test_missing_ffmpeg_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    monkeypatch.setattr("clients.audio_extractor.shutil.which", lambda name: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # simulate the package being absent
    with pytest.raises(MediaProcessingError, match="ffmpeg is not available"):
        AudioExtractor().ffmpeg_executable()


# ------------------------------------------------------- real ffmpeg (local)
def _real_ffmpeg() -> str | None:
    try:
        return AudioExtractor().ffmpeg_executable()
    except MediaProcessingError:
        return None


requires_ffmpeg = pytest.mark.skipif(_real_ffmpeg() is None, reason="ffmpeg is not available")


def _make_clip(path: Path, seconds: int, with_audio: bool) -> None:
    command = [_real_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
               "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}"]
    if with_audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    command += ["-c:v", "mpeg4", str(path)]
    subprocess.run(command, check=True, capture_output=True, timeout=60)


@requires_ffmpeg
def test_real_ffmpeg_extracts_and_segments_audio(tmp_path):
    clip = tmp_path / "lecture.mp4"
    _make_clip(clip, seconds=5, with_audio=True)
    chunks = AudioExtractor(segment_seconds=2).extract_audio_chunks(clip, tmp_path / "audio")
    assert len(chunks) == 3  # 5 s in 2 s segments
    assert all(chunk.stat().st_size > 0 and chunk.read_bytes()[:3] in (b"ID3", b"\xff\xf3", b"\xff\xfb") for chunk in chunks)


@requires_ffmpeg
def test_real_ffmpeg_rejects_video_without_audio(tmp_path):
    clip = tmp_path / "silent.mp4"
    _make_clip(clip, seconds=1, with_audio=False)
    with pytest.raises(UnsupportedMediaError, match="no audio track"):
        AudioExtractor().extract_audio_chunks(clip, tmp_path / "audio")
