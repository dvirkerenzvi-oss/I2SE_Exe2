"""Fetch lecture recordings / transcripts from URLs (REQ-18, UC-06).

Handles:

* University **Zoom share links** (``zoom.us/rec/share/...`` / ``.../rec/play/...``):
  the share page and Zoom's play-info endpoint are searched for the embedded
  transcript (VTT) track — preferred, no transcription needed — or the MP4 stream.
  Passcode-protected or expired recordings produce a clear, actionable error.
* Direct transcript URLs (``.vtt`` / ``.srt`` / ``.txt``) and direct media URLs
  (``.mp4``, ``.mp3`` ...), detected by extension or ``Content-Type``.
* Plain HTML transcript pages (their visible text is used).

All requests of one fetch share a cookie-keeping ``httpx.Client`` (Zoom media URLs
are tied to the share-page session). Media is streamed to disk with a size cap.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx

from models.exceptions import ContentUnavailableError, UnsupportedMediaError

logger = logging.getLogger("classroom_assistant.recordings")

TRANSCRIPT_EXTENSIONS = frozenset({".vtt", ".srt", ".txt"})
MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg", ".3gp",
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac",
})
TRANSCRIPT_CONTENT_TYPES = ("text/vtt", "application/x-subrip", "text/srt", "text/plain")
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/130.0 Safari/537.36 ClassroomAssistant",
    "Accept-Language": "en-US,en;q=0.9,he;q=0.8",
}
MAX_TEXT_BYTES = 10 * 1024 * 1024
MAX_MEDIA_BYTES = 1024 * 1024 * 1024  # 1 GB

ZOOM_TRANSCRIPT_KEYS = ("transcriptUrl", "transcript_url", "ccUrl", "vttUrl", "closedCaptionUrl")
ZOOM_MEDIA_KEYS = ("viewMp4Url", "mp4Url", "playUrl", "downloadUrl", "audioUrl")
ZOOM_ACCESS_MESSAGE = (
    "The Zoom recording could not be accessed automatically (it may require a passcode, sign-in, "
    "or have expired). Download the recording's transcript (.vtt) or MP4 from Zoom and upload it instead."
)
YOUTUBE_MESSAGE = (
    "YouTube links cannot be summarized directly. Upload the recording file or its transcript "
    "(.vtt / .srt / .txt) instead."
)


@dataclass
class FetchedRecording:
    """Result of :meth:`RecordingClient.fetch`: either transcript text or a downloaded media file."""

    source_url: str
    text: Optional[str] = None        # transcript / caption / page text
    media_path: Optional[Path] = None  # downloaded audio/video file (inside the caller's work dir)
    is_html: bool = False


class RecordingClient:
    def __init__(
        self,
        timeout: float = 60.0,
        max_media_bytes: int = MAX_MEDIA_BYTES,
        max_text_bytes: int = MAX_TEXT_BYTES,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.timeout = timeout
        self.max_media_bytes = max_media_bytes
        self.max_text_bytes = max_text_bytes
        self._transport = transport

    @staticmethod
    def is_zoom_url(url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return (host == "zoom.us" or host.endswith(".zoom.us") or host.endswith(".zoom.com")) and "/rec/" in parsed.path

    @staticmethod
    def is_youtube_url(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in ("youtu.be", "youtube.com") or host.endswith(".youtube.com")

    # ----------------------------------------------------------------- entry
    def fetch(self, url: str, work_dir: Path) -> FetchedRecording:
        """Resolve ``url`` to transcript text or a media file downloaded into ``work_dir``."""
        if self.is_youtube_url(url):
            raise ContentUnavailableError(YOUTUBE_MESSAGE)
        try:
            with httpx.Client(
                follow_redirects=True, timeout=self.timeout, headers=BROWSER_HEADERS, transport=self._transport
            ) as http:
                if self.is_zoom_url(url):
                    return self._fetch_zoom(http, url, work_dir)
                return self._fetch_generic(http, url, work_dir)
        except httpx.HTTPError as exc:
            raise ContentUnavailableError(f"The recording URL could not be reached: {exc}") from exc

    # --------------------------------------------------------------- generic
    def _fetch_generic(self, http: httpx.Client, url: str, work_dir: Path, referer: Optional[str] = None) -> FetchedRecording:
        extension = Path(urlparse(url).path).suffix.lower()
        headers = {"Referer": referer} if referer else None
        with http.stream("GET", url, headers=headers) as response:
            self._raise_for_status(response, url)
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if extension in MEDIA_EXTENSIONS or content_type.startswith(("video/", "audio/")):
                suffix = extension if extension in MEDIA_EXTENSIONS else _suffix_for(content_type)
                return FetchedRecording(url, media_path=self._save_stream(response, work_dir / f"download{suffix}"))
            if extension in TRANSCRIPT_EXTENSIONS or content_type in TRANSCRIPT_CONTENT_TYPES or content_type == "text/html":
                text = self._read_text(response)
                return FetchedRecording(url, text=text, is_html=content_type == "text/html")
        raise UnsupportedMediaError(
            "The URL does not point to a supported recording (video/audio) or transcript (.vtt/.srt/.txt)."
        )

    # ------------------------------------------------------------------ zoom
    def _fetch_zoom(self, http: httpx.Client, url: str, work_dir: Path) -> FetchedRecording:
        response = http.get(url)
        if response.status_code in (401, 403, 404, 410):
            raise ContentUnavailableError(ZOOM_ACCESS_MESSAGE)
        self._raise_for_status(response, url)
        page_url = str(response.url)
        page = response.text
        if _looks_like_passcode_page(page_url, page):
            raise ContentUnavailableError(ZOOM_ACCESS_MESSAGE)

        transcript_url, media_url = _find_zoom_urls(page, page_url)
        if not (transcript_url or media_url):
            info = self._zoom_play_info(http, page_url, page)
            if info:
                transcript_url, media_url = _find_zoom_urls(json.dumps(info), page_url)

        if transcript_url:
            try:
                return self._fetch_generic(http, transcript_url, work_dir, referer=page_url)
            except (ContentUnavailableError, UnsupportedMediaError) as exc:
                logger.warning("Zoom transcript track unavailable (%s); trying the media stream", exc)
        if media_url:
            with http.stream("GET", media_url, headers={"Referer": page_url}) as media:
                if media.status_code >= 400:
                    raise ContentUnavailableError(ZOOM_ACCESS_MESSAGE)
                return FetchedRecording(url, media_path=self._save_stream(media, work_dir / "zoom_recording.mp4"))
        raise ContentUnavailableError(ZOOM_ACCESS_MESSAGE)

    def _zoom_play_info(self, http: httpx.Client, page_url: str, page: str) -> Optional[dict]:
        """Query Zoom's play-info endpoint used by the web player (best effort)."""
        file_id = _zoom_file_id(page_url, page)
        if not file_id:
            return None
        parsed = urlparse(page_url)
        info_url = f"{parsed.scheme}://{parsed.netloc}/nws/recording/1.0/play/info/{file_id}"
        try:
            response = http.get(info_url, params={"canPlayFromShare": "true"}, headers={"Referer": page_url})
            data = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        if isinstance(data, dict):
            return data.get("result") if isinstance(data.get("result"), dict) else data
        return None

    # ------------------------------------------------------------- streaming
    def _read_text(self, response: httpx.Response) -> str:
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > self.max_text_bytes:
                raise UnsupportedMediaError("The transcript is too large (limit 10 MB).")
        return _decode_text(bytes(data))

    def _save_stream(self, response: httpx.Response, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with open(destination, "wb") as handle:
            for chunk in response.iter_bytes(1 << 20):
                written += len(chunk)
                if written > self.max_media_bytes:
                    raise UnsupportedMediaError("The recording is too large to process (limit 1 GB).")
                handle.write(chunk)
        if written == 0:
            raise ContentUnavailableError("The recording URL returned an empty file.")
        return destination

    @staticmethod
    def _raise_for_status(response: httpx.Response, url: str) -> None:
        if response.status_code >= 400:
            raise ContentUnavailableError(
                f"The recording URL is not accessible (HTTP {response.status_code}). "
                "Make sure the link is public, or upload the file instead."
            )


# ------------------------------------------------------------------ helpers
def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1255", "latin-1"):  # cp1255: legacy Hebrew Windows exports
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _suffix_for(content_type: str) -> str:
    return {
        "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov", "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/ogg": ".ogg",
        "audio/webm": ".webm", "audio/flac": ".flac",
    }.get(content_type, ".bin")


def _unescape_json_url(value: str) -> str:
    try:
        return json.loads(f'"{value}"')  # handles \/ and & escapes
    except ValueError:
        return value.replace("\\/", "/")


def _find_zoom_urls(text: str, base_url: str) -> tuple[Optional[str], Optional[str]]:
    """Locate the transcript (VTT) and MP4 stream URLs in a Zoom page or play-info JSON."""

    def by_keys(keys: tuple[str, ...]) -> Optional[str]:
        for key in keys:
            match = re.search(rf'["\']?{key}["\']?\s*[:=]\s*["\']([^"\']+)["\']', text)
            if match and match.group(1).strip():
                return urljoin(base_url, _unescape_json_url(match.group(1).strip()))
        return None

    transcript = by_keys(ZOOM_TRANSCRIPT_KEYS)
    if not transcript:
        match = re.search(r'https?:(?:\\?/){2}[^"\'\s<>]+?\.vtt(?:\?[^"\'\s<>]*)?', text)
        transcript = _unescape_json_url(match.group(0)) if match else None
    media = by_keys(ZOOM_MEDIA_KEYS)
    if not media:
        match = re.search(r'https?:(?:\\?/){2}[^"\'\s<>]+?\.(?:mp4|m4a)(?:\?[^"\'\s<>]*)?', text)
        media = _unescape_json_url(match.group(0)) if match else None
    return transcript, media


def _zoom_file_id(page_url: str, page: str) -> Optional[str]:
    match = re.search(r"/rec/play/([^/?#]+)", page_url)
    if match:
        return match.group(1)
    match = re.search(r'fileId["\']?\s*[:=]\s*["\']([A-Za-z0-9_.\-]+)["\']', page)
    return match.group(1) if match else None


def _looks_like_passcode_page(page_url: str, page: str) -> bool:
    lowered = page.lower()
    return (
        "/rec/component-page" in page_url
        or "passcode" in urlparse(page_url).path.lower()
        or 'id="passcode"' in lowered
        or "enter the passcode" in lowered
        or "this recording is passcode protected" in lowered
    )
