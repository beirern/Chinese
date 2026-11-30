"""Local speech-to-text with Whisper (mlx-whisper on Apple Silicon)."""

import os
import re
import threading

import numpy as np

SAMPLE_RATE = 16000
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
# Steers Whisper towards traditional characters; it otherwise often writes simplified.
INITIAL_PROMPT = "以下是繁體中文的句子。"
# Phrases Whisper tends to invent from silence or noise (learned from video subtitles).
HALLUCINATIONS = re.compile(
    r"字幕|訂閱|订阅|點讚|点赞|按讚|以下是繁體中文|請不吝|明鏡與點點|詞曲|作詞|作曲|编曲|編曲|李宗盛|謝謝觀看|感謝觀看|谢谢观看"
)
# Recordings quieter than this (RMS) are treated as silence without running Whisper.
MIN_RMS = 0.002
# Clear speech scores around -0.2; noise transcribed as words scores around -2.
MIN_AVG_LOGPROB = -1.0

_lock = threading.Lock()


class SpeechError(Exception):
    pass


def _whisper():
    try:
        import mlx_whisper
    except ImportError as error:
        raise SpeechError("mlx-whisper is not installed. Run `uv sync` on an Apple Silicon Mac.") from error
    return mlx_whisper


def _fullwidth_punctuation(text):
    for ascii_mark, wide in ((",", "，"), ("?", "？"), ("!", "！"), (":", "："), (";", "；")):
        text = re.sub(rf"(?<=[㐀-鿿]){re.escape(ascii_mark)}\s*", wide, text)
    return text


def transcribe(audio):
    """Transcribe mono 16 kHz float32 audio to Chinese text ('' if nothing was said)."""
    if not len(audio) or float(np.sqrt(np.mean(np.square(audio)))) < MIN_RMS:
        return ""
    whisper = _whisper()
    with _lock:  # MLX inference is not safe to run concurrently.
        result = whisper.transcribe(
            audio,
            path_or_hf_repo=WHISPER_MODEL,
            language="zh",
            initial_prompt=INITIAL_PROMPT,
            condition_on_previous_text=False,
            # No retries at higher temperatures: they rarely help short clips and
            # can stall a turn for several seconds on noise.
            temperature=0.0,
        )
    text = "".join(
        segment["text"] for segment in result.get("segments", [])
        # Low average log-probability means Whisper was guessing (usually noise).
        if segment.get("no_speech_prob", 0) < 0.6 and segment.get("avg_logprob", 0) > MIN_AVG_LOGPROB
    ).strip()
    if HALLUCINATIONS.search(text):
        return ""
    return _fullwidth_punctuation(text)


def pcm16_to_audio(data):
    """Convert little-endian 16-bit mono PCM bytes to float32 samples."""
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768


def warm_up():
    """Load Whisper's weights so the first transcription is fast."""
    noise = np.random.default_rng(0).normal(0, 0.01, SAMPLE_RATE // 2).astype(np.float32)
    transcribe(noise)
