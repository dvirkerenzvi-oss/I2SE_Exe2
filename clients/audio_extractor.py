"""ffmpeg wrapper: extract compressed mono speech audio from lecture recordings (REQ-18).

Video/audio uploads are converted to 16 kHz mono MP3 at 32 kbit/s and split into
20-minute segments (~4.8 MB each), so every piece stays far below Groq Whisper's
25 MB per-file limit regardless of the lecture's length.

The ffmpeg binary is resolved from ``FFMPEG_PATH``, then the system ``PATH``, then
the static build bundled by the ``imageio-ffmpeg`` package (no system install needed).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from models.exceptions import MediaProcessingError, UnsupportedMediaError

logger = logging.getLogger("classroom_assistant.audio")

SEGMENT_SECONDS = 20 * 60
AUDIO_BITRATE = "32k"
SAMPLE_RATE = 16_000
CHUNK_PATTERN = "audio_%03d.mp3"
NO_AUDIO_MARKERS = ("does not contain any stream", "matches no streams", "output file is empty")


class AudioExtractor:
    def __init__(
        self,
        ffmpeg_path: Optional[str] = None,
        segment_seconds: int = SEGMENT_SECONDS,
        bitrate: str = AUDIO_BITRATE,
        timeout: float = 1800.0,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.segment_seconds = segment_seconds
        self.bitrate = bitrate
        self.timeout = timeout

    def ffmpeg_executable(self) -> str:
        candidate = self.ffmpeg_path or os.getenv("FFMPEG_PATH") or shutil.which("ffmpeg")
        if candidate:
            return candidate
        try:
            import imageio_ffmpeg

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as exc:  # package missing or binary unavailable for this platform
            raise MediaProcessingError(
                "ffmpeg is not available on the server. Install requirements.txt (imageio-ffmpeg) "
                "or set FFMPEG_PATH."
            ) from exc

    def build_command(self, source: Path, output_dir: Path) -> list[str]:
        return [
            self.ffmpeg_executable(),
            "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(source),
            "-vn",                      # drop video
            "-ac", "1",                 # mono
            "-ar", str(SAMPLE_RATE),    # 16 kHz is what Whisper uses internally
            "-c:a", "libmp3lame", "-b:a", self.bitrate,
            "-f", "segment", "-segment_time", str(self.segment_seconds), "-reset_timestamps", "1",
            str(output_dir / CHUNK_PATTERN),
        ]

    def extract_audio_chunks(self, source: Path, output_dir: Path) -> list[Path]:
        """Write audio segments into ``output_dir`` and return them in playback order."""
        output_dir.mkdir(parents=True, exist_ok=True)
        command = self.build_command(Path(source), output_dir)
        try:
            result = subprocess.run(command, capture_output=True, timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise MediaProcessingError("Extracting audio from the recording took too long.") from exc
        except OSError as exc:
            raise MediaProcessingError(f"ffmpeg could not be started: {exc}") from exc

        chunks = sorted(p for p in output_dir.glob("audio_*.mp3") if p.stat().st_size > 0)
        if result.returncode != 0 or not chunks:
            stderr = result.stderr.decode("utf-8", "replace").strip()
            logger.warning("ffmpeg failed (exit %s): %s", result.returncode, stderr[-500:])
            if any(marker in stderr.lower() for marker in NO_AUDIO_MARKERS) or result.returncode == 0:
                raise UnsupportedMediaError("The uploaded recording has no audio track to transcribe.")
            raise UnsupportedMediaError(
                "The uploaded file could not be decoded as a video or audio recording."
            )
        return chunks
