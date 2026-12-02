"""Local, read-only Chinese–English lookup. Never creates words or cards."""

import gzip
import re
from collections import defaultdict
from functools import cache
from pathlib import Path

from django.db.models import Q
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET

from .models import Word
from .transcripts import fold

DATA_PATH = Path(__file__).parent / "data" / "cedict.txt.gz"
ENTRY = re.compile(r"^(\S+) (\S+) \[([^]]+)\] /(.+)/$")
TAIWAN_READING = re.compile(r"Taiwan pr\. \[([^]]+)\]")


def pinyin_marks(reading):
    """Convert CEDICT's numbered syllables; preserve its word boundaries."""
    def syllable(match):
        text, tone = match[1].replace("u:", "ü").replace("U:", "Ü"), int(match[2])
        if tone in (0, 5):
            return text
        lower = text.lower()
        index = next((lower.index(v) for v in ("a", "e") if v in lower), None)
        if index is None:
            index = lower.index("o") if "ou" in lower else next(
                (i for i in range(len(lower) - 1, -1, -1) if lower[i] in "iouü"), None
            )
        if index is None:
            return text
        vowel = text[index]
        marked = {"a": "āáǎà", "e": "ēéěè", "i": "īíǐì", "o": "ōóǒò", "u": "ūúǔù", "ü": "ǖǘǚǜ"}[vowel.lower()][tone - 1]
        return text[:index] + (marked.upper() if vowel.isupper() else marked) + text[index + 1:]
    return re.sub(r"([A-Za-züÜ:]+)([0-5])", syllable, reading)


def main_entry(entries):
    """CC-CEDICT lists surnames and place names first (師 Shī); prefer an ordinary entry."""
    return next((e for e in entries if not e["pinyin"][:1].isupper()), entries[0])


def short_definition(entry, limit=200):
    """Up to three meanings, without cross-references, variants and measure words."""
    meanings = [
        d for d in entry["definitions"]
        if d and not d.startswith(("variant of", "old variant", "CL:", "see ", "Taiwan pr."))
    ]
    return ("; ".join(meanings[:3]) or "; ".join(entry["definitions"]))[:limit]


@cache
def dictionary():
    entries = defaultdict(list)
    with gzip.open(DATA_PATH, "rt", encoding="utf-8") as source:
        for line in source:
            match = ENTRY.match(line.rstrip())
            if not match:
                continue
            traditional, simplified, reading, definitions = match.groups()
            taiwan = TAIWAN_READING.search(definitions)
            entry = {
                "traditional": traditional, "simplified": simplified,
                "pinyin": pinyin_marks(taiwan[1] if taiwan else reading),
                "taiwan_reading": bool(taiwan),
                "definitions": definitions.split("/"), "source": "CC-CEDICT",
            }
            for form in {fold(traditional), fold(simplified)}:
                entries[form].append(entry)
    return dict(entries)


def saved_entries(forms, lesson_id):
    """Reuse the reader's spelling and lesson preferences, including aliases."""
    words = Word.objects.filter(
        Q(traditional__in=forms) | Q(simplified__in=forms)
        | Q(traditional__contains="/") | Q(simplified__contains="/")
        | Q(traditional__contains="裏") | Q(simplified__contains="裏")
        | Q(traditional__contains="爲") | Q(simplified__contains="爲")
    ).prefetch_related("review_cards", "lessons")
    entries = defaultdict(list)
    for word in words:
        entry = {
            "id": word.pk, "traditional": word.traditional, "simplified": word.simplified,
            "pinyin": word.pinyin, "definitions": [word.english], "source": "Your vocabulary",
            "url": reverse("word-detail", args=[word.pk]),
            "in_lesson": any(str(lesson.pk) == lesson_id for lesson in word.lessons.all()),
            "skills": [
                {"label": card.get_skill_display(), "state": "Suspended" if card.suspended else card.get_state_display()}
                for card in word.review_cards.all()
            ],
        }
        for form in {fold(part.strip()) for value in (word.traditional, word.simplified) for part in value.split("/")}:
            if form in forms:
                entries[form].append(entry)
    return entries


@require_GET
def lookup(request):
    exact = request.GET.get("exact") == "1"
    text = request.GET.get("text", "")
    if exact:
        text = text.strip()
    if not text.strip() or len(text) > 240:
        return JsonResponse({"error": "Select between 1 and 240 characters."}, status=400)
    try:
        offset = int(request.GET.get("offset", "0"))
    except ValueError:
        return JsonResponse({"error": "Invalid character position."}, status=400)
    if not 0 <= offset < len(text):
        return JsonResponse({"error": "Invalid character position."}, status=400)

    # Every candidate must contain the clicked character. Longer words win;
    # selection bypasses guessing entirely. Bound work even on arbitrary input.
    candidates = [(0, len(text))] if exact else [
        (start, end)
        for start in range(max(0, offset - 49), offset + 1)
        for end in range(offset + 1, min(len(text), start + 50) + 1)
        if all("\u3400" <= char <= "\u9fff" or "\U00020000" <= char <= "\U000323af" for char in text[start:end])
    ]
    candidates.sort(key=lambda span: (-(span[1] - span[0]), span[0]))
    forms = {text[start:end] for start, end in candidates}
    saved = saved_entries(forms | {fold(form) for form in forms}, request.GET.get("lesson", ""))
    try:
        external = dictionary()
        available = True
    except (OSError, EOFError):
        external, available = {}, False
    for start, end in candidates:
        form = fold(text[start:end])
        entries = saved.get(form) or external.get(form)
        if entries:
            if form in saved:
                entries = sorted(entries, key=lambda entry: (not entry["in_lesson"], entry["traditional"] != text[start:end]))
            return JsonResponse({"text": text[start:end], "start": start, "end": end, "entries": entries, "available": available})
    return JsonResponse({"text": text if exact else text[offset], "entries": [], "available": available})
