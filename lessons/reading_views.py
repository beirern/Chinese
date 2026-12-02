"""Pages for finding and reading material: Today, Library, a lesson's text,
words, a word's examples, and search."""

import copy
import unicodedata
from datetime import timedelta
from collections import Counter, defaultdict

from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

from . import srs
from .models import AnkiProgress, Lesson, Review, ReviewCard, Source, Word
from .transcripts import (
    HAN_RE,
    Line,
    Matcher,
    convert_script,
    corpus_sentences,
    examples_for,
    fold,
    highlight,
    lesson_blocks,
    sentence_counts,
    video_time_url,
    youtube_id,
    TIME_RE,
)
from .player import player_data
from .views import words_for_filter

STATE_FILTERS = {
    "new": "New",
    "learning": "Learning",
    "review": "Reviewing",
    "missing": "Keep missing",
    "suspended": "Suspended",
    "in-text": "In a transcript",
}
SKILL_LETTERS = {"recognition": "R", "writing": "W", "listening": "L"}


def progress_of(word):
    """The word's last Anki snapshot, if any (kept for reference on the word page)."""
    try:
        return word.anki_progress
    except AnkiProgress.DoesNotExist:
        return None


def cards_of(word):
    """skill -> ReviewCard, using prefetched review_cards."""
    return {card.skill: card for card in word.review_cards.all()}


def card_state(card):
    if card is None:
        return "none", "Not in review"
    if card.suspended:
        return "suspended", "Suspended"
    return card.state, card.get_state_display()


def state_of(word):
    """(css key, label) for a word's recognition card: the site's main status."""
    return card_state(cards_of(word).get(ReviewCard.Skill.RECOGNITION))


def is_known(word):
    card = cards_of(word).get(ReviewCard.Skill.RECOGNITION)
    return card is not None and not card.suspended and card.state in srs.STARTED


def skill_dots(word):
    cards = cards_of(word)
    dots = []
    for skill, label in ReviewCard.Skill.choices:
        key, state_label = card_state(cards.get(skill))
        dots.append({"letter": SKILL_LETTERS[skill], "key": key, "title": f"{label}: {state_label}"})
    return dots


def next_due(word):
    dues = [c.due for c in cards_of(word).values() if c.due and not c.suspended and c.state in srs.STARTED]
    return min(dues, default=None)


def again_counts():
    """word_id -> number of Again answers across all skills (including imported Anki ones)."""
    return dict(
        Review.objects.filter(rating=Review.Rating.AGAIN)
        .values_list("card__word").annotate(n=Count("id")).values_list("card__word", "n")
    )


def toneless(text):
    """Lowercase pinyin without tone marks or spaces, for searching."""
    stripped = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return stripped.lower().replace(" ", "").replace("ü", "v")


def word_matches(word, query):
    if HAN_RE.search(query):
        folded = fold(query)
        return folded in fold(word.traditional) or folded in fold(word.simplified)
    plain = toneless(query)
    return plain in toneless(word.pinyin) or query.lower() in word.english.lower()


def all_words():
    return list(Word.objects.select_related("anki_progress").prefetch_related("review_cards"))


def text_lessons():
    return (
        Lesson.objects.exclude(source_text="")
        .select_related("source")
        .prefetch_related("vocabulary")
    )


def home(request):
    lessons = Lesson.objects.select_related("source").annotate(word_count=Count("vocabulary", distinct=True))
    recent = list(lessons.order_by("-created_at", "-id")[:4])
    latest_with_words = lessons.filter(word_count__gt=0).order_by("-created_at", "-id").first()

    srs.ensure_cards()
    word_total = Word.objects.filter(lessons__isnull=False).distinct().count()
    state_counts = Counter(
        ReviewCard.objects.filter(skill=ReviewCard.Skill.RECOGNITION, suspended=False, word__lessons__isnull=False)
        .distinct().values_list("state", flat=True)
    )
    queued = srs.queue()
    due = {**srs.counts(queued["cards"]), "held_back": queued["held_back"]}
    missed_counts = sorted(again_counts().items(), key=lambda pair: -pair[1])[:4]
    missed_words = Word.objects.in_bulk([word_id for word_id, _ in missed_counts])
    missed = [{"word": missed_words[word_id], "count": count} for word_id, count in missed_counts if word_id in missed_words]

    sample = None
    latest_text = text_lessons().order_by("-created_at", "-id").first()
    if latest_text:
        matcher = Matcher(all_words())
        vocabulary = {word.pk for word in latest_text.vocabulary.all()}
        best_score = -1
        for block in lesson_blocks(latest_text, matcher):
            if not isinstance(block, Line) or len(block.text) > 48:
                continue
            score = sum(1 for piece in block.segments if piece["words"] and piece["words"][0].pk in vocabulary)
            if score > best_score:
                best_score, sample = score, block
        if sample:
            for piece in sample.segments:
                piece["hit"] = bool(piece["words"]) and piece["words"][0].pk in vocabulary

    return render(request, "lessons/home.html", {
        "today": timezone.localdate(),
        "word_total": word_total,
        "lesson_count": Lesson.objects.count(),
        "reviewing": state_counts.get(ReviewCard.State.REVIEW, 0),
        "learning": state_counts.get(ReviewCard.State.LEARNING, 0) + state_counts.get(ReviewCard.State.RELEARNING, 0),
        "new": state_counts.get(ReviewCard.State.NEW, 0),
        "due": due,
        "forecast": srs.forecast(),
        "has_reviews": Review.objects.exists(),
        "latest_with_words": latest_with_words,
        "latest_text": latest_text,
        "sample": sample,
        "recent": recent,
        "missed": missed,
        "journal_words": latest_with_words.vocabulary.order_by("?")[:4] if latest_with_words else [],
    })


def lesson_list(request):
    kind = request.GET.get("kind", "")
    if kind not in Source.Kind.values:
        kind = ""
    with_text = request.GET.get("transcript") == "1"

    lessons = Lesson.objects.select_related("source").annotate(
        word_count=Count("vocabulary", distinct=True),
        known_count=Count(
            "vocabulary",
            filter=Q(vocabulary__review_cards__skill=ReviewCard.Skill.RECOGNITION, vocabulary__review_cards__state__in=srs.STARTED),
            distinct=True,
        ),
    ).order_by("source__name", "source__creator", "id")
    kind_counts = Counter(lessons.values_list("source__kind", flat=True))
    if kind:
        lessons = lessons.filter(source__kind=kind)
    if with_text:
        lessons = lessons.exclude(source_text="")

    by_source = defaultdict(list)
    for lesson in lessons:
        lesson.known_percent = round(lesson.known_count / lesson.word_count * 100) if lesson.word_count else None
        by_source[lesson.source_id].append(lesson)

    sources = Source.objects.all()
    if kind:
        sources = sources.filter(kind=kind)
    shelves, songs = [], []
    for source in sources:
        source_lessons = by_source.get(source.pk, [])
        if not source_lessons and (kind or with_text):
            continue
        if source.kind == Source.Kind.SONG:
            songs += source_lessons
            continue
        shelves.append({"source": source, "lessons": source_lessons, "key": f"source-{source.pk}"})
    if songs:
        shelves.append({"songs": True, "lessons": songs, "key": "songs"})
    for shelf in shelves:  # shown on the collapsed heading
        words = sum(lesson.word_count for lesson in shelf["lessons"])
        known = sum(lesson.known_count for lesson in shelf["lessons"])
        shelf["known_percent"] = round(known / words * 100) if words else None
        shelf["with_text"] = sum(1 for lesson in shelf["lessons"] if lesson.source_text)

    return render(request, "lessons/lesson_list.html", {
        "shelves": shelves,
        "kind": kind,
        "with_text": with_text,
        "kinds": [(value, label, kind_counts.get(value, 0)) for value, label in Source.Kind.choices if kind_counts.get(value)],
        "lesson_total": sum(kind_counts.values()),
        "source_total": Source.objects.count(),
        "has_sources": Source.objects.exists(),
    })


def lesson_detail(request, pk):
    lesson = get_object_or_404(
        Lesson.objects.select_related("source").prefetch_related(
            Prefetch("vocabulary", queryset=Word.objects.prefetch_related("review_cards")),
            "sentences",
        ),
        pk=pk,
    )
    has_text = bool(lesson.source_text.strip())
    video_id = youtube_id(lesson.source_text_url)
    # Any timestamped line will do: a script may open with an untimed cast list or stage direction.
    can_watch = bool(video_id and has_text and any(TIME_RE.match(line.strip()) for line in lesson.source_text.splitlines()))
    tab = request.GET.get("tab", "")
    if tab not in ("transcript", "vocabulary", "saved") and not (tab == "watch" and can_watch):
        tab = "transcript" if has_text else "vocabulary"
    vocabulary = list(lesson.vocabulary.all())
    vocabulary_ids = {word.pk for word in vocabulary}

    words = all_words()
    matcher = Matcher(words)
    published_simplified = has_text and matcher.is_simplified(lesson.source_text)
    published = "simplified" if published_simplified else "traditional"
    script = request.GET.get("script", "")
    if script not in ("traditional", "simplified"):
        script = "traditional"  # traditional characters are the site's main display form
    display = lesson
    if has_text and script != published:
        display = copy.copy(lesson)
        display.source_text = convert_script(lesson.source_text, script)
    blocks = lesson_blocks(display, matcher) if has_text else []
    occurrences = Counter()
    for block in blocks:
        if not isinstance(block, Line):
            continue
        if block.seconds is not None:
            # Times open the built-in player when there is one, otherwise YouTube.
            block.time_url = (f"?tab=watch&t={block.seconds:g}" if can_watch
                              else video_time_url(lesson.source_text_url, block.seconds))
        for piece in block.segments:
            if not piece["words"]:
                continue
            word = piece["words"][0]
            occurrences[word.pk] += 1
            piece["word"] = word
            piece["alternatives"] = ",".join(str(w.pk) for w in piece["words"][1:])
            piece["classes"] = " ".join(filter(None, [
                "tw",
                "lw" if word.pk in vocabulary_ids else "",
                "known" if is_known(word) else "new",
                "dir" if piece.get("direction") else "",
            ]))

    panel_words = {}
    if has_text and tab == "transcript":
        present = set(occurrences)
        for block in blocks:
            if isinstance(block, Line):
                present.update(w.pk for piece in block.segments for w in piece["words"])
        by_char = defaultdict(list)
        for word in words:
            for char in set(word.traditional):
                if HAN_RE.match(char):
                    by_char[char].append(word)
        sentences = corpus_sentences(text_lessons(), matcher)
        word_by_id = {word.pk: word for word in words}
        for word_id in present:
            word = word_by_id[word_id]
            state, label = state_of(word)
            related = []
            for char in dict.fromkeys(word.traditional):
                for other in by_char.get(char, []):
                    if other.pk != word.pk and other not in related and len(related) < 6:
                        related.append(other)
            panel_words[word_id] = {
                "traditional": word.traditional,
                "simplified": word.simplified,
                "pinyin": word.pinyin,
                "english": word.english,
                "url": reverse("word-detail", args=[word.pk]),
                "state": state,
                "stateLabel": label,
                "skills": [
                    {"label": skill_label, "key": card_state(cards_of(word).get(skill))[0], "state": card_state(cards_of(word).get(skill))[1]}
                    for skill, skill_label in ReviewCard.Skill.choices
                ],
                "inLesson": word_id in vocabulary_ids,
                "examples": [
                    {
                        "text": s.text,
                        "source": f"{s.lesson.title} · {s.lesson.source.get_kind_display()}",
                        "url": reverse("lesson-detail", args=[s.lesson.pk]) + f"#line-{s.line}",
                    }
                    for s in examples_for(word_id, sentences, limit=2, exclude_lesson=lesson.pk)
                ],
                "related": [
                    {"traditional": r.traditional, "pinyin": r.pinyin, "english": r.english, "url": reverse("word-detail", args=[r.pk])}
                    for r in related
                ],
            }

    vocabulary_rows = []
    for word in vocabulary:
        state, label = state_of(word)
        vocabulary_rows.append({"word": word, "state": state, "label": label, "count": occurrences.get(word.pk, 0)})

    return render(request, "lessons/lesson_detail.html", {
        "lesson": lesson,
        "tab": tab,
        "has_text": has_text,
        "blocks": blocks,
        "has_speakers": any(isinstance(b, Line) and b.speaker for b in blocks),
        "is_simplified": script == "simplified",
        "script": script,
        "published_script": published,
        "converted": has_text and script != published,
        "vocabulary_rows": vocabulary_rows,
        "missing_from_text": [row["word"] for row in vocabulary_rows if has_text and not row["count"]],
        "saved_sentences": list(lesson.sentences.all()),
        "panel_words": panel_words,
        "can_watch": can_watch,
        "video_id": video_id,
        "player": player_data(blocks, state_of, lesson.translations) if tab == "watch" else None,
        "has_translations": bool(lesson.translations),
        "practice_query": f"scope=lessons&lesson={lesson.pk}",
    })


def word_detail(request, pk):
    srs.ensure_cards()
    word = get_object_or_404(Word.objects.select_related("anki_progress").prefetch_related("review_cards"), pk=pk)
    words = all_words()
    matcher = Matcher(words)
    sentences = corpus_sentences(text_lessons(), matcher)
    examples = [
        {"sentence": s, "pieces": highlight(s, word, matcher)}
        for s in examples_for(word.pk, sentences, limit=8)
    ]
    total_examples = len({(s.lesson.pk, s.text) for s in sentences if word.pk in s.word_ids})

    characters = []
    for char in dict.fromkeys(word.traditional):
        if not HAN_RE.match(char):
            continue
        single = next((w for w in words if w.traditional == char and w.pk != word.pk), None)
        others = [w for w in words if char in w.traditional and w.pk != word.pk and w is not single][:8]
        characters.append({"char": char, "single": single, "others": others})

    state, label = state_of(word)
    cards = []
    for skill, skill_label in ReviewCard.Skill.choices:
        card = cards_of(word).get(skill)
        if card is None:
            continue
        key, card_label = card_state(card)
        reviews = list(card.reviews.all())
        cards.append({
            "card": card, "label": skill_label, "key": key, "state": card_label,
            "reviews": len(reviews),
            "lapses": sum(1 for r in reviews if r.rating == Review.Rating.AGAIN),
            "strength": srs.interval_label(timedelta(days=card.stability)) if card.stability else None,
        })
    history = Review.objects.filter(card__word=word).select_related("card").order_by("-reviewed_at", "-id")[:12]
    return render(request, "lessons/word_detail.html", {
        "word": word,
        "cards": cards,
        "history": history,
        "progress": progress_of(word),
        "state": state,
        "state_label": label,
        "lessons": word.lessons.select_related("source"),
        "examples": examples,
        "total_examples": total_examples,
        "saved_sentences": word.sentences.select_related("lesson__source"),
        "characters": characters,
    })


def word_list(request):
    scope = request.GET.get("scope", "all")
    source_id = request.GET.get("source", "")
    lesson_ids = request.GET.getlist("lesson")
    query = request.GET.get("q", "").strip()
    state = request.GET.get("state", "")
    if state not in STATE_FILTERS:
        state = ""

    words = list(
        words_for_filter(scope, source_id, lesson_ids)
        .prefetch_related("review_cards", Prefetch("lessons", queryset=Lesson.objects.only("id", "title")))
    )
    counts = sentence_counts(corpus_sentences(text_lessons(), Matcher(all_words())))
    if query:
        words = [word for word in words if word_matches(word, query)]
    if state in ("new", "learning", "review", "suspended"):
        wanted = {"learning": {"learning", "relearning"}}.get(state, {state})
        words = [word for word in words if state_of(word)[0] in wanted]
    elif state == "missing":
        misses = again_counts()
        words = sorted((word for word in words if misses.get(word.pk, 0) >= 2), key=lambda word: -misses[word.pk])
    elif state == "in-text":
        words = [word for word in words if counts.get(word.pk)]

    rows = []
    for word in words:
        rows.append({"word": word, "dots": skill_dots(word), "due": next_due(word), "count": counts.get(word.pk, 0)})

    filter_query = request.GET.copy()
    filter_query.pop("state", None)
    return render(request, "lessons/word_list.html", {
        "rows": rows,
        "words": words,
        "sources": Source.objects.prefetch_related("lessons"),
        "scope": scope,
        "selected_source": source_id,
        "selected_lessons": lesson_ids,
        "query": query,
        "state": state,
        "state_filters": STATE_FILTERS.items(),
        "filter_query": filter_query.urlencode(),
        "word_total": Word.objects.filter(lessons__isnull=False).distinct().count(),
    })


def search(request):
    query = request.GET.get("q", "").strip()
    words, lessons, lines = [], [], []
    if query:
        words = [word for word in all_words() if word_matches(word, query)][:30]
        lessons = list(
            Lesson.objects.select_related("source")
            .filter(Q(title__icontains=query) | Q(description__icontains=query) | Q(source__name__icontains=query))[:20]
        )
        folded = fold(query)
        if HAN_RE.search(query):
            matcher = Matcher([])  # line search is plain text; no word matching needed
            seen = set()
            for sentence in corpus_sentences(text_lessons(), matcher):
                text = fold(sentence.text)
                key = (sentence.lesson.pk, sentence.text)
                if folded in text and key not in seen:
                    seen.add(key)
                    start = text.index(folded)
                    end = start + len(folded)
                    lines.append({
                        "sentence": sentence,
                        "before": sentence.text[:start],
                        "hit": sentence.text[start:end],
                        "after": sentence.text[end:],
                    })
                if len(lines) >= 40:
                    break
    return render(request, "lessons/search.html", {
        "search_query": query,
        "words": words,
        "lessons": lessons,
        "lines": lines,
    })
