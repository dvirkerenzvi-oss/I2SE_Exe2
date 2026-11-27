"""Turn caption / transcript files into compact plain text for the LLM (REQ-18, REQ-19).

Supports WebVTT (incl. Zoom cloud-recording transcripts), SubRip (.srt), plain text
and HTML transcript pages.  Timestamps, cue numbers, styling tags and the rolling
duplicate lines produced by live captions are removed, and consecutive lines of the
same speaker are merged — this typically shrinks a caption file by 40-60 %, saving
LLM tokens without losing content.
"""

from __future__ import annotations

import html
import re

TIMING_LINE = re.compile(r"^\s*(\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3}\s*-->\s*(\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3}")
VOICE_TAG = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]+)>", re.IGNORECASE)
ANY_TAG = re.compile(r"<[^>]+>")
SPEAKER_LINE = re.compile(r"^([^:\n]{1,60}):\s+(.+)$")
BLOCK_HEADERS = ("NOTE", "STYLE", "REGION")


def is_timed_captions(text: str) -> bool:
    head = text.lstrip("﻿ \r\n")[:2000]
    return head.upper().startswith("WEBVTT") or any(TIMING_LINE.match(line) for line in head.splitlines())


def parse_transcript(text: str) -> str:
    """Normalize any supported transcript format to plain text."""
    text = (text or "").replace("﻿", "").replace("\r\n", "\n").replace("\r", "\n")
    if is_timed_captions(text):
        return parse_timed_captions(text)
    if re.search(r"<(html|body|p|div)[\s>]", text[:5000], re.IGNORECASE):
        return html_to_text(text)
    return _collapse_whitespace(text)


def parse_timed_captions(text: str) -> str:
    """Parse WebVTT / SRT cues into speaker-merged plain text."""
    lines: list[str] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        rows = [row.strip() for row in block.strip().split("\n") if row.strip()]
        if not rows:
            continue
        first = rows[0]
        if first.upper().startswith("WEBVTT") or first.split(" ")[0].upper() in BLOCK_HEADERS:
            continue  # file header, comments and styling blocks
        timing_index = next((i for i, row in enumerate(rows) if TIMING_LINE.match(row)), None)
        if timing_index is None:
            continue  # not a cue
        for row in rows[timing_index + 1:]:
            cleaned = _clean_cue_text(row)
            if cleaned:
                lines.append(cleaned)
    return _merge_lines(lines)


def html_to_text(page: str) -> str:
    page = re.sub(r"<(script|style|noscript|head)[^>]*>.*?</\1>", " ", page, flags=re.IGNORECASE | re.DOTALL)
    page = re.sub(r"<br\s*/?>|</(p|div|li|h\d|tr)>", "\n", page, flags=re.IGNORECASE)
    return _collapse_whitespace(html.unescape(ANY_TAG.sub(" ", page)))


def _clean_cue_text(row: str) -> str:
    row = VOICE_TAG.sub(lambda m: f"{m.group(1).strip()}: ", row)  # <v Speaker> → "Speaker: "
    row = ANY_TAG.sub("", row)  # <c.color>, <i>, inline <00:00:01.000> timestamps
    return re.sub(r"\s+", " ", html.unescape(row)).strip()


def _merge_lines(lines: list[str]) -> str:
    """Drop rolling-caption duplicates and merge consecutive lines of the same speaker.

    "Name: text" prefixes are treated as speaker labels only when most cues carry one
    (as in Zoom transcripts), so a caption like "Today: UML diagrams" is not a speaker.
    """
    labelled = sum(1 for line in lines if SPEAKER_LINE.match(line))
    speakers_enabled = bool(lines) and labelled / len(lines) >= 0.6
    merged: list[tuple[str | None, str]] = []
    for line in lines:
        match = SPEAKER_LINE.match(line) if speakers_enabled else None
        speaker, content = (match.group(1).strip(), match.group(2).strip()) if match else (None, line)
        if merged:
            prev_speaker, prev_content = merged[-1]
            if content == prev_content or prev_content.endswith(content):
                continue  # repeated caption line
            if speaker is None or speaker == prev_speaker:
                if content.startswith(prev_content):  # rolling caption grew: keep the longer version
                    merged[-1] = (prev_speaker, content)
                else:
                    merged[-1] = (prev_speaker, f"{prev_content} {content}")
                continue
        merged.append((speaker, content))
    return "\n".join(f"{speaker}: {content}" if speaker else content for speaker, content in merged)


def _collapse_whitespace(text: str) -> str:
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
