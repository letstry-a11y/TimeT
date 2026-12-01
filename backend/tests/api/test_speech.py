import io
import wave

import pytest

from app.api.v1.endpoints import speech

PATH = "/api/v1/conversation/transcribe"


def audio(*, channels=1, rate=16000, frames=4000, sample=b"\x00\x08"):
    file = io.BytesIO()
    with wave.open(file, "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(sample * frames * channels)
    return file.getvalue()


@pytest.mark.asyncio
async def test_private_dictation_requires_identity(client):
    response = await client.post(PATH, content=audio(), headers={"Content-Type": "audio/wav"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_dictation_validation_and_no_persistence(authenticated_client, monkeypatch):
    post = authenticated_client.post
    headers = {"Content-Type": "audio/wav"}
    monkeypatch.setattr(speech.settings, "SPEECH_SERVICE_URL", "")
    assert (await post(PATH, content=audio(), headers=headers)).status_code == 503
    monkeypatch.setattr(speech.settings, "SPEECH_SERVICE_URL", "http://dictation.test")
    assert (await post(PATH, json={"text": "dictate"})).status_code == 415
    assert (await post(PATH, content=b"x" * (speech.MAX_BYTES + 1), headers=headers)).status_code == 413
    for invalid in (audio(channels=2), audio(rate=8000), audio(frames=300), audio()[:-40], audio(sample=b"\x00\x00"), b"invalid"):
        assert (await post(PATH, content=invalid, headers=headers)).status_code == 422

    class LocalEngine:
        def __init__(self, *, timeout, trust_env):
            assert trust_env is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, *, files, data):
            assert url == "http://dictation.test/inference"
            assert files["file"][1] == audio()
            assert data["language"] == "zh"
            return speech.httpx.Response(200, json={"text": "  我的读书笔记  "}, request=speech.httpx.Request("POST", url))

    monkeypatch.setattr(speech.httpx, "AsyncClient", LocalEngine)
    response = await post(PATH, content=audio(), headers=headers)
    assert response.json() == {"text": "我的读书笔记"}
    assert (await authenticated_client.get("/api/v1/conversation/messages")).json()["items"] == []
