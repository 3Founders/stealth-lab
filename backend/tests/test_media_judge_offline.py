"""Judges for the files a step makes (app/execution/media_judge.py), offline with fake models."""
from __future__ import annotations

import asyncio
import io

from app.execution import media_judge as mj


def _png(color=(200, 30, 30)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, "PNG")
    return buf.getvalue()


STEP = {"order": 2, "title": "Make the product photo", "prompt": "A photo of the red mug on a desk", "kind": "prompt"}
RUN = {"id": "r1", "input": "my red mug"}


def test_files_are_grouped_by_judge():
    g = mj.kinds(STEP, [("mug.png", _png()), ("voice.mp3", b"ID3xx"), ("notes.md", b"text")])
    assert set(g) == {"photo", "audio"}
    g = mj.kinds({"title": "Plot monthly revenue"}, [("out.png", _png())])
    assert set(g) == {"chart"}
    assert set(mj.kinds(STEP, [("sales_chart.png", _png())])) == {"chart"}
    assert mj.kinds(STEP, [("a.csv", b"1,2")]) == {}


def test_a_failed_photo_fails_the_review_with_reasons():
    seen = []

    async def vision(messages):
        seen.append(messages)
        return {"verdict": "fail", "problems": ["the mug is blue"]}
    got = asyncio.run(mj.review(STEP, RUN, "Here is the photo.", [("mug.png", _png())], ask_vision=vision))
    assert got == {"verdict": "fail", "problems": ["photo: the mug is blue"], "by": {"photo": "fail"}}
    parts = seen[0][1]["content"]
    assert seen[0][0]["content"] == mj.PHOTO_PROMPT and any(p.get("type") == "image_url" for p in parts)
    assert "my red mug" in parts[0]["text"]


def test_audio_is_sent_as_input_audio_and_silence_from_the_model_is_unjudged():
    seen = []

    async def listen(messages):
        seen.append(messages)
        return None
    got = asyncio.run(mj.review(STEP, RUN, "", [("v.wav", b"RIFF....WAVE")], ask_audio=listen))
    assert got["verdict"] == "unjudged" and got["by"] == {"audio": "unjudged"}
    part = seen[0][1]["content"][1]
    assert part["type"] == "input_audio" and part["input_audio"]["format"] == "wav"


def test_a_chart_uses_chart_rules_and_passes():
    async def vision(messages):
        assert messages[0]["content"] == mj.CHART_PROMPT
        return {"verdict": "pass", "problems": []}
    got = asyncio.run(mj.review({"title": "Bar chart of sales"}, RUN, "", [("c.png", _png())], ask_vision=vision))
    assert got["verdict"] == "pass"


def test_no_media_no_review():
    assert asyncio.run(mj.review(STEP, RUN, "", [("a.txt", b"x")])) is None
