"""Ephemeral dictation for the conversation composer."""
import asyncio
import struct
import io
import wave
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import get_current_user
from app.core.config import settings

router = APIRouter()
MAX_BYTES = 60 * 16000 * 2 + 44
speech_slots = asyncio.Semaphore(1)


def validate_pcm(payload: bytes) -> None:
    try:
        with wave.open(io.BytesIO(payload)) as audio:
            frames = audio.getnframes()
            if (
                audio.getnchannels() == 1 and audio.getsampwidth() == 2 and
                audio.getframerate() == 16000 and 3200 <= frames <= 60 * 16000
            ):
                pcm = audio.readframes(frames)
                if len(pcm) == frames * 2:
                    if any(abs(sample) >= 32 for (sample,) in struct.iter_unpack("<h", pcm)):
                        return
                    raise HTTPException(422, "No audible speech")
    except (wave.Error, EOFError):
        pass
    raise HTTPException(422, "Expected mono 16 kHz PCM audio, between 0.2 and 60 seconds")


@router.post("/transcribe", dependencies=[Depends(get_current_user)])
async def transcribe(request: Request, language: Literal["zh", "en"] = "zh"):
    if not settings.SPEECH_SERVICE_URL:
        raise HTTPException(503, "Dictation service is offline")
    if request.headers.get("content-type", "").partition(";")[0].lower() != "audio/wav":
        raise HTTPException(415, "Expected audio/wav")
    payload = bytearray()
    try:
        async with asyncio.timeout(20):
            async for chunk in request.stream():
                if len(payload) + len(chunk) > MAX_BYTES:
                    raise HTTPException(413, "Recording exceeds 60 seconds")
                payload.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "Audio upload timed out") from None
    validate_pcm(payload)
    if speech_slots.locked():
        raise HTTPException(429, "Dictation is busy. Try again shortly.")
    async with speech_slots:
        fields = {"language": language, "response_format": "json", "temperature": "0"}
        if language == "zh":
            fields["prompt"] = "以下是普通话简体中文对话。"
        try:
            async with httpx.AsyncClient(timeout=65, trust_env=False) as service:
                result = await service.post(
                    settings.SPEECH_SERVICE_URL.rstrip("/") + "/inference",
                    data=fields, files={"file": ("utterance.wav", bytes(payload), "audio/wav")},
                )
                result.raise_for_status()
                value = result.json().get("text")
        except (ValueError, AttributeError, httpx.HTTPError):
            raise HTTPException(503, "Dictation service unavailable") from None
        if not isinstance(value, str) or not value.strip():
            raise HTTPException(422, "No speech recognized")
        return {"text": value.strip()}
