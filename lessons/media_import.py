"""Turn a YouTube video or an audio file into a draft lesson.

The pipeline runs locally in a background thread: download the audio (yt-dlp),
transcribe it (mlx-whisper, the same model as chat), convert to Taiwan
traditional characters (OpenCC; Whisper writes mostly simplified), then ask a
headless Codex (`codex exec`) to fix misheard words and add punctuation.
Each job is a JSON file under IMPORT_DIR, so nothing reaches the database until
the user reviews the prefilled lesson form and saves it.
"""

import json
import re
import shutil
import subprocess
import threading
import traceback
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .transcripts import HAN_RE, HAN_RUN_RE, convert_script, fold, format_time, max_match

CODEX_MODEL = "gpt-6.1-terra"
CODEX_EFFORT = "medium"
CLEANUP_TIMEOUT = 15 * 60
JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
# Whisper repeats a syllable when it loses track over music ("啊啊啊啊啊啊…").
REPEAT_RE = re.compile(r"(.)\1{3,}")
MAX_SINGLE_CHARACTERS = 150  # single characters listed; every multi-character word is always listed
DEFAULT_SINGLE_CHARACTERS = 20  # most frequent single characters ticked by default

STEPS = {
    "queued": "Waiting to start",
    "downloading": "Downloading audio",
    "transcribing": "Transcribing speech (about a fifth of the audio's length)",
    "cleaning": "Correcting the transcript (a minute or two)",
    "translating": "Translating each line into English (a minute or two)",
    "done": "Ready to review",
    "failed": "Failed",
}

CLEANUP_SYSTEM = (
    "You correct automatic speech-recognition transcripts of Mandarin Chinese for a learner "
    "who studies Taiwan-standard traditional characters."
)
CLEANUP_PROMPT = """Below is a Whisper transcript, one segment per line as `number|time|text`. It has been converted to traditional characters but has no punctuation and contains recognition errors.

For each line that needs it, return a corrected version:
- Fix words that were misheard, using the context of the whole story (character names, place names, idioms, homophones such as 大汗/大旱).
- Use Taiwan-standard traditional characters.
- Add Chinese punctuation (，。？！：「」), ending each line with a sentence-final mark where it is a complete sentence.
- Keep the speaker's actual words. Do not paraphrase, summarize, translate or merge lines.
Leave correct lines out of `lines`.

List in `drop` the lines that are not real speech: subtitle credits, requests to subscribe, text that isn't Mandarin, repeated filler from music or noise, and garbled song lyrics you cannot reconstruct with confidence.
List in `uncertain` lines you corrected or kept but are still unsure about.
Also give: `title`, the episode or video title as spoken or as best inferred, in traditional Chinese (for example 第一集 哪吒出世); `description`, one or two plain English sentences describing what happens, for a learner who wants context before watching; and `names`, the proper nouns (people, places, titles) that appear.
{hint}
Video title: {video_title}

Transcript:
{transcript}"""

TRANSLATE_PROMPT = """You translate Mandarin Chinese dialogue into English for a learner who reads Taiwan-standard traditional characters. They will read your English next to each line while watching, to check the meaning of a line they half understood.

Translate every line below, one English line per Chinese line, as `number|text`.
- Translate the meaning naturally and fairly closely, so the learner can map it back to the Chinese. Do not add explanations or notes.
- Use the context of the whole story. A line may be the second half of a sentence; translate it as that fragment.
- Write names in pinyin without tones as the show uses them (Nezha, Li Jing, Chentang Pass, King Zhou, Lady Yin).
- Keep exclamations short (啊 → "Ah!", 是 → "Yes.").

Episode: {title}
Summary: {description}

Lines:
{transcript}"""

TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"line": {"type": "integer"}, "english": {"type": "string"}},
                "required": ["line", "english"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["lines"],
    "additionalProperties": False,
}

CLEANUP_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "names": {"type": "array", "items": {"type": "string"}},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"line": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["line", "text"],
                "additionalProperties": False,
            },
        },
        "drop": {"type": "array", "items": {"type": "integer"}},
        "uncertain": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["title", "description", "names", "lines", "drop", "uncertain"],
    "additionalProperties": False,
}


class MediaImportError(Exception):
    pass


# --- Job files ---------------------------------------------------------------

def import_dir():
    path = Path(getattr(settings, "IMPORT_DIR", settings.BASE_DIR / "imports"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _job_path(job_id):
    if not JOB_ID_RE.match(job_id or ""):
        raise KeyError(job_id)
    return import_dir() / job_id / "job.json"


def load_job(job_id):
    try:
        return json.loads(_job_path(job_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        raise KeyError(job_id)


def save_job(job):
    path = _job_path(job["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def update_job(job, **changes):
    job.update(changes)
    save_job(job)


def recent_jobs(limit=10):
    jobs = []
    for path in import_dir().glob("*/job.json"):
        try:
            jobs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    jobs.sort(key=lambda job: job.get("created", ""), reverse=True)
    for job in jobs:
        job["created_at"] = datetime.fromisoformat(job["created"]) if job.get("created") else None
    return jobs[:limit]


def create_job(*, source_id, url="", upload=None, hint=""):
    job = {
        "id": uuid.uuid4().hex[:12],
        "created": timezone.now().isoformat(),
        "status": "queued",
        "source_id": source_id,
        "url": url,
        "filename": upload.name if upload else "",
        "hint": hint,
        "video_title": "",
        "lines": [],
        "notes": [],
    }
    save_job(job)
    if upload is not None:
        target = import_dir() / job["id"] / ("upload" + Path(upload.name).suffix.lower())
        with open(target, "wb") as out:
            for chunk in upload.chunks():
                out.write(chunk)
        job["audio_path"] = str(target)
        save_job(job)
    return job


def is_running(job_id):
    return any(thread.name == f"import-{job_id}" and thread.is_alive() for thread in threading.enumerate())


def mark_if_interrupted(job):
    """A job left unfinished by a server restart has no thread; show it as failed."""
    if job["status"] not in ("done", "failed") and not is_running(job["id"]):
        update_job(job, status="failed", error="The import was interrupted because the server stopped. Start it again.")
    return job


def start_job(job):
    threading.Thread(target=run_job, args=(job["id"],), daemon=True, name=f"import-{job['id']}").start()


def run_job(job_id):
    job = load_job(job_id)
    try:
        if job["url"]:
            update_job(job, status="downloading")
            info = download_audio(job["url"], import_dir() / job_id)
            update_job(job, audio_path=info["path"], video_title=info["title"], channel=info["channel"],
                       duration=info["duration"], url=info["url"])
        update_job(job, status="transcribing")
        segments = transcribe_file(job["audio_path"])
        lines = clean_segments(segments)
        if not lines:
            raise MediaImportError("No speech was recognised in the audio.")
        update_job(job, lines=lines, whisper_lines=lines)  # kept so the correction can be redone
        update_job(job, status="cleaning")
        try:
            result = codex_cleanup(lines, job.get("video_title") or job.get("filename", ""), job.get("hint", ""))
            lines = apply_cleanup(lines, result)
            update_job(job, lines=lines, title=result["title"].strip(), description=result["description"].strip(),
                       names=[n.strip() for n in result["names"] if n.strip()], cleaned=True)
        except MediaImportError as error:
            job["notes"].append(f"Correction with Codex was skipped: {error} The transcript is Whisper's uncorrected output.")
            update_job(job, cleaned=False)
        update_job(job, status="translating")
        try:
            translations = codex_translate(job["lines"], job.get("title", ""), job.get("description", ""))
            update_job(job, translations=translations)
        except MediaImportError as error:
            job["notes"].append(f"Line translations were skipped: {error}")
            update_job(job, translations={})
        words = word_candidates(job["lines"], job.get("names", []))
        update_job(job, words=words, selected=default_selection(words), status="done")
    except Exception as error:  # the page shows the failure; the traceback goes to the server log
        traceback.print_exc()
        update_job(job, status="failed", error=str(error) or error.__class__.__name__)
    finally:
        audio = job.get("audio_path")
        if audio and Path(audio).exists():
            Path(audio).unlink()  # keep only the transcript, not the audio


# --- Download and transcription ----------------------------------------------

def download_audio(url, directory):
    import yt_dlp
    from yt_dlp.utils import DownloadError

    options = {
        "format": "bestaudio[ext=m4a]/bestaudio",
        "outtmpl": str(directory / "audio.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "js_runtimes": {"node": {}},
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            path = ydl.prepare_filename(info)
    except DownloadError as error:
        raise MediaImportError(f"Could not download the video: {error}") from error
    return {
        "path": path,
        "title": info.get("title", ""),
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": info.get("duration") or 0,
        "url": info.get("webpage_url") or url,
    }


def load_audio(path):
    """Decode any audio or video file to mono 16 kHz float32 samples."""
    import av
    import numpy as np

    from .speech import SAMPLE_RATE

    try:
        container = av.open(path)
    except av.error.FFmpegError as error:
        raise MediaImportError("The file could not be read as audio.") from error
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    chunks = []
    with container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().reshape(-1))
    if not chunks:
        raise MediaImportError("The file has no audio track.")
    return np.concatenate(chunks).astype(np.float32)


def transcribe_file(path):
    from . import speech

    audio = load_audio(path)
    whisper = speech._whisper()
    with speech._lock:  # shared with chat: MLX inference must not run concurrently
        result = whisper.transcribe(
            audio,
            path_or_hf_repo=speech.WHISPER_MODEL,
            language="zh",
            initial_prompt=speech.INITIAL_PROMPT,
            # Carrying text between windows sends long videos into repetition loops.
            condition_on_previous_text=False,
            # Word timings make segment starts and ends match the speech; without
            # them Whisper rounds to whole seconds and includes leading silence.
            word_timestamps=True,
        )
    return result.get("segments", [])


def clean_segments(segments):
    """Drop Whisper's usual noise and convert to traditional characters: [{"t", "text"}]."""
    from .speech import HALLUCINATIONS, MIN_AVG_LOGPROB

    lines = []
    for segment in segments:
        text = segment.get("text", "").strip()
        if not text or HALLUCINATIONS.search(text):
            continue
        if segment.get("no_speech_prob", 0) > 0.6 and segment.get("avg_logprob", 0) < MIN_AVG_LOGPROB:
            continue
        if segment.get("compression_ratio", 0) > 2.4:  # "URL URL URL …" style loops
            continue
        visible = re.sub(r"\s", "", text)
        if len(HAN_RE.findall(text)) < len(visible) * 0.5:  # mostly not Chinese
            continue
        text = convert_script(REPEAT_RE.sub(r"\1\1\1", text), "traditional")
        if lines and lines[-1]["text"] == text and len(text) <= 2:  # 喔 / 喔 / 喔
            continue
        start = round(float(segment.get("start", 0)), 1)
        if lines and start <= lines[-1]["t"]:
            # Start times identify lines (translations are keyed by them), so keep them distinct.
            start = round(lines[-1]["t"] + 0.1, 1)
        lines.append({"t": start, "end": max(start, round(float(segment.get("end", start)), 1)), "text": text})
    return lines


# --- Cleanup with headless Codex ---------------------------------------------

def cleanup_prompt(lines, video_title, hint=""):
    transcript = "\n".join(f"{i}|{format_time(line['t'])}|{line['text']}" for i, line in enumerate(lines, 1))
    return CLEANUP_PROMPT.format(
        transcript=transcript,
        video_title=video_title or "(unknown)",
        hint=f"\nNotes from the learner about names and context: {hint}\n" if hint else "",
    )


def run_codex(prompt, schema):
    """Run `codex exec` in a read-only sandbox; its reply must match `schema`."""
    import tempfile

    binary = shutil.which("codex")
    if not binary:
        raise MediaImportError("the `codex` command was not found.")
    with tempfile.TemporaryDirectory(dir=import_dir()) as directory:
        schema_file, output = Path(directory) / "schema.json", Path(directory) / "reply.json"
        schema_file.write_text(json.dumps(schema))
        command = [
            binary, "exec", "-m", CODEX_MODEL, "-c", f"model_reasoning_effort={CODEX_EFFORT}",
            "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-rules",
            "--color", "never", "--output-schema", str(schema_file), "-o", str(output), "-",
        ]
        try:
            completed = subprocess.run(
                command, input=prompt, capture_output=True, text=True, timeout=CLEANUP_TIMEOUT,
                cwd=directory,  # no project files or instructions in reach
            )
        except subprocess.TimeoutExpired as error:
            raise MediaImportError("Codex did not finish within 15 minutes.") from error
        try:
            result = json.loads(output.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            detail = (completed.stderr or completed.stdout).strip().splitlines()
            raise MediaImportError(f"Codex returned no result ({detail[-1] if detail else f'exit code {completed.returncode}'}).")
    if not isinstance(result, dict) or not all(key in result for key in schema["required"]):
        raise MediaImportError("Codex's reply did not match the expected format.")
    return result


def codex_cleanup(lines, video_title, hint=""):
    return run_codex(CLEANUP_SYSTEM + "\n\n" + cleanup_prompt(lines, video_title, hint), CLEANUP_SCHEMA)


def codex_translate(lines, title="", description=""):
    """English for each line, keyed by its start time as written in the full text."""
    transcript = "\n".join(f"{i}|{line['text']}" for i, line in enumerate(lines, 1))
    prompt = TRANSLATE_PROMPT.format(
        title=title or "(unknown)", description=description or "(none)", transcript=transcript,
    )
    result = run_codex(prompt, TRANSLATE_SCHEMA)
    english = {item["line"]: item["english"].strip() for item in result["lines"] if item["english"].strip()}
    return {
        format_time(line["t"], precise=True): english[number]
        for number, line in enumerate(lines, 1) if number in english
    }


def apply_cleanup(lines, result):
    """Apply the agent's corrections (1-based line numbers) to the Whisper lines."""
    fixes = {item["line"]: item["text"].strip() for item in result.get("lines", [])}
    drop = set(result.get("drop", []))
    uncertain = set(result.get("uncertain", []))
    cleaned = []
    for number, line in enumerate(lines, 1):
        if number in drop:
            continue
        text = fixes.get(number, line["text"])
        if not HAN_RE.search(text):
            continue
        cleaned.append({**line, "text": text, "uncertain": number in uncertain})
    return cleaned


def source_text(lines):
    """The lesson's full text: one `[start-end] line` per segment (mm:ss.s)."""
    def stamp(line):
        times = format_time(line["t"], precise=True)
        if line.get("end"):
            times += "-" + format_time(line["end"], precise=True)
        return f"[{times}]"
    return "\n".join(f"{stamp(line)} {line['text']}" for line in lines)


# --- Candidate vocabulary -----------------------------------------------------

def default_selection(words):
    """Indexes ticked by default: every multi-character word and the most frequent
    single characters, leaving out proper nouns. `words` is sorted by frequency."""
    singles = [i for i, w in enumerate(words) if len(w["traditional"]) == 1 and not w["name"]]
    multi = [i for i, w in enumerate(words) if len(w["traditional"]) > 1 and not w["name"]]
    return sorted(multi + singles[:DEFAULT_SINGLE_CHARACTERS])


def segment(text, forms, longest):
    """The dictionary words in `text`, split as in transcripts.max_match; single
    characters missing from `forms` (punctuation-free leftovers) are skipped."""
    words = []
    for run in HAN_RUN_RE.findall(text):
        words.extend(t for t in max_match(run, forms, longest) if len(t) > 1 or fold(t) in forms)
    return words


def word_candidates(lines, names=()):
    """Words in the transcript that aren't known yet, most frequent first.

    Segments each line by longest match over CC-CEDICT, the saved words and
    the proper nouns the agent listed. A saved word's own values are used so the
    lesson form reuses it without a conflict.
    """
    from .dictionary import dictionary, main_entry, short_definition
    from .models import ReviewCard, Word

    cedict = dictionary()
    saved = {}
    for word in Word.objects.order_by("pk"):
        for value in (word.traditional, word.simplified):
            for form in value.split("/"):
                saved.setdefault(fold(form.strip()), word)
    started = set(
        ReviewCard.objects.filter(skill=ReviewCard.Skill.RECOGNITION, suspended=False)
        .exclude(state=ReviewCard.State.NEW).values_list("word_id", flat=True)
    )
    name_forms = {fold(name) for name in names if 1 < len(name) <= 8}
    forms = set(cedict) | set(saved) | name_forms
    longest = max(len(form) for form in forms)

    counts, first_line = Counter(), {}
    for line in lines:
        for token in segment(line["text"], forms, longest):
            counts[token] += 1
            first_line.setdefault(token, line)

    candidates, singles = [], 0
    for token, count in counts.most_common():
        key = fold(token)
        if len(token) == 1:
            if singles >= MAX_SINGLE_CHARACTERS:
                continue
            singles += 1
        word = saved.get(key)
        if word and word.pk in started:
            continue
        line = first_line[token]
        item = {"count": count, "t": line["t"], "line": line["text"], "name": key in name_forms}
        if word:
            item.update(traditional=word.traditional, simplified=word.simplified, pinyin=word.pinyin,
                        english=word.english, saved=True)
        elif key in cedict:
            entry = main_entry(cedict[key])
            item.update(traditional=token, simplified=entry["simplified"], pinyin=entry["pinyin"],
                        english=short_definition(entry), saved=False)
        else:  # a proper noun CC-CEDICT doesn't have
            item.update(traditional=token, simplified=convert_script(token, "simplified"), pinyin="",
                        english="(name)", saved=False)
        candidates.append(item)
    return candidates
