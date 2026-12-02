import csv
from collections import Counter
import io
import json
import math
from datetime import timedelta
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.db.models import Count, Max
from django.db.models.functions import TruncDate
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.db import transaction
from django.forms import formset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import media_import, speech
from .chat import CHAT_MODEL, CHAT_PROVIDER, ChatError, stream_reply, warm_up
from .anki_sync import AnkiSyncError, sync_anki_progress
from .anki_fields import with_anki_context, word_anki_fields
from .models import AnkiProgress, JournalEntry, Lesson, Source, Word
from .forms import JournalEntryForm
from .transcripts import format_time, video_time_url


def chat(request):
    return render(request, "lessons/chat.html", {"model": CHAT_MODEL, "provider": CHAT_PROVIDER})


@require_POST
def chat_warm(request):
    try:
        speech.warm_up()
        warm_up()
    except (ChatError, speech.SpeechError) as error:
        return JsonResponse({"error": str(error)}, status=502)
    return JsonResponse({"ok": True})


MAX_RECORDING_SECONDS = 30


@require_POST
def chat_transcribe(request):
    """Transcribe a recording sent as raw 16 kHz mono 16-bit PCM."""
    data = request.body
    max_bytes = MAX_RECORDING_SECONDS * speech.SAMPLE_RATE * 2
    if len(data) % 2 or not data:
        return JsonResponse({"error": "Expected 16-bit PCM audio."}, status=400)
    if len(data) > max_bytes:
        return JsonResponse({"error": f"Recordings are limited to {MAX_RECORDING_SECONDS} seconds."}, status=400)
    try:
        text = speech.transcribe(speech.pcm16_to_audio(data))
    except speech.SpeechError as error:
        return JsonResponse({"error": str(error)}, status=502)
    return JsonResponse({"text": text})


@require_POST
def chat_send(request):
    try:
        history = json.loads(request.body)["messages"]
        messages_in = [
            {"role": m["role"], "content": str(m["content"])}
            for m in history
            if m["role"] in ("user", "assistant")
        ]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "Invalid chat history."}, status=400)
    if not messages_in or messages_in[-1]["role"] != "user":
        return JsonResponse({"error": "The last message must be from you."}, status=400)

    chunks = stream_reply(messages_in)
    try:
        first = next(chunks, "")
    except ChatError as error:
        return JsonResponse({"error": str(error)}, status=502)

    def body():
        yield first
        try:
            yield from chunks
        except ChatError as error:
            yield f"\n\n[Error: {error}]"

    return StreamingHttpResponse(body(), content_type="text/plain; charset=utf-8")


def journal_list(request):
    return render(request, "lessons/journal_list.html", {"entries": JournalEntry.objects.all()})


def journal_detail(request, pk):
    entry = get_object_or_404(JournalEntry, pk=pk)
    return render(request, "lessons/journal_detail.html", {"entry": entry})


def journal_save(request, pk=None):
    entry = get_object_or_404(JournalEntry, pk=pk) if pk is not None else None
    form = JournalEntryForm(request.POST if request.method == "POST" else None, instance=entry)
    if request.method == "POST" and form.is_valid():
        entry = form.save()
        messages.success(request, "Journal entry saved.")
        return redirect("journal-detail", pk=entry.pk)
    return render(request, "lessons/journal_form.html", {"form": form, "entry": entry})


class LessonForm(forms.ModelForm):
    class Meta:
        model = Lesson
        fields = ("source", "title", "description", "source_text", "source_text_url")
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "source_text": forms.Textarea(attrs={"rows": 12}),
        }


class SourceForm(forms.ModelForm):
    class Meta:
        model = Source
        fields = ("kind", "name", "creator", "url")


class LessonWordEntryForm(forms.Form):
    traditional = forms.CharField(max_length=100, label="Traditional")
    simplified = forms.CharField(max_length=100, label="Simplified")
    pinyin = forms.CharField(max_length=200, help_text="Tone marks; separate words with spaces, keeping syllables within a word together (for example, shénme shíhòu).")
    english = forms.CharField(max_length=255, label="English meaning")
    confirm_new_reading = forms.BooleanField(
        required=False,
        label="This is a different reading; save it as a new word",
    )


LessonWordFormSet = formset_factory(LessonWordEntryForm, extra=1, can_delete=True)


def word_conflict_message(existing_values, entered_values, existing_label):
    differences = []
    for label, existing, entered in zip(
        ("Simplified", "English meaning"), existing_values, entered_values
    ):
        if existing != entered:
            differences.append(f'{label}: {existing_label} “{existing}”; entered “{entered}”.')
    return " ".join(differences)


def progress(request):
    data = progress_data()
    history = data["history"]

    week_ago = timezone.localdate() - timedelta(days=7)
    comparison_available = bool(history and history[0]["day"] <= week_ago)
    week_ago_lessons = week_ago_words = 0
    if comparison_available:
        for row in history:
            if row["day"] > week_ago:
                break
            week_ago_lessons = row["lesson_total"]
            week_ago_words = row["word_total"]

    return render(request, "lessons/progress.html", {
        **data,
        "review_stats": review_stats(),
        "history": reversed(history),
        "comparison_available": comparison_available,
        "week_ago": week_ago,
        "week_ago_lessons": week_ago_lessons,
        "week_ago_words": week_ago_words,
        "lessons_added_this_week": data["lesson_total"] - week_ago_lessons,
        "words_added_this_week": data["word_total"] - week_ago_words,
    })


def review_stats():
    """Answers per day, recent retention, and card states per skill."""
    from . import srs
    from .models import Review, ReviewCard

    if not ReviewCard.objects.exists():
        return None
    today = timezone.localdate()
    start, _ = srs.day_bounds()
    since = start - timedelta(days=13)
    per_day = Counter(
        timezone.localtime(when).date()
        for when in Review.objects.filter(reviewed_at__gte=since).values_list("reviewed_at", flat=True)
    )
    days = [today - timedelta(days=offset) for offset in range(13, -1, -1)]
    peak = max((per_day.get(day, 0) for day in days), default=0) or 1
    graded = list(Review.objects.filter(reviewed_at__gte=start - timedelta(days=30)).values_list("rating", flat=True))
    css = {"new": "new", "learning": "learning", "review": "reviewing", "relearning": "relearning", "suspended": "suspended"}
    skills = []
    for skill, label in ReviewCard.Skill.choices:
        cards = ReviewCard.objects.filter(skill=skill, word__lessons__isnull=False).distinct()
        states = Counter("suspended" if suspended else state for state, suspended in cards.values_list("state", "suspended"))
        total = sum(states.values())
        skills.append({
            "label": label,
            "total": total,
            "segments": [
                {"label": name, "css": css[key], "count": states.get(key, 0), "percent": round(states.get(key, 0) / total * 100, 2) if total else 0}
                for key, name in (("new", "New"), ("learning", "Learning"), ("review", "Reviewing"), ("relearning", "Relearning"), ("suspended", "Suspended"))
            ],
        })
    return {
        "daily": [{"day": day, "count": per_day.get(day, 0), "height": round(per_day.get(day, 0) / peak * 100)} for day in days],
        "total_14": sum(per_day.values()),
        "retention": round(sum(1 for r in graded if r > 1) / len(graded) * 100) if graded else None,
        "skills": skills,
    }


def progress_data():
    lesson_counts = {
        row["day"]: row["added"]
        for row in Lesson.objects.annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(added=Count("id"))
    }
    word_counts = {
        row["day"]: row["added"]
        for row in Word.objects.filter(lessons__isnull=False)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(added=Count("id", distinct=True))
    }

    history = []
    lesson_total = word_total = 0
    for day in sorted(lesson_counts.keys() | word_counts.keys()):
        lessons_added = lesson_counts.get(day, 0)
        words_added = word_counts.get(day, 0)
        lesson_total += lessons_added
        word_total += words_added
        history.append({
            "day": day,
            "lessons_added": lessons_added,
            "words_added": words_added,
            "lesson_total": lesson_total,
            "word_total": word_total,
        })

    return {
        "history": history,
        "chart": progress_chart(history),
        "anki_status_chart": anki_status_chart(word_total),
        "lesson_total": lesson_total,
        "word_total": word_total,
        "tracking_started": history[0]["day"] if history else None,
    }


def anki_status_chart(word_total):
    if not word_total:
        return None

    rows = list(
        Word.objects.filter(lessons__isnull=False)
        .values("anki_progress__state")
        .annotate(count=Count("id", distinct=True), last_sync=Max("anki_progress__synced_at"))
    )
    last_synced = max((row["last_sync"] for row in rows if row["last_sync"]), default=None)
    if last_synced is None:
        return None

    counts = {row["anki_progress__state"]: row["count"] for row in rows}
    categories = [
        (AnkiProgress.State.NEW, "New"),
        (AnkiProgress.State.LEARNING, "Learning"),
        (AnkiProgress.State.REVIEWING, "Reviewing"),
        (AnkiProgress.State.RELEARNING, "Relearning"),
        (AnkiProgress.State.SUSPENDED, "Suspended"),
        (None, "No Anki match"),
    ]
    return {
        "last_synced": last_synced,
        "segments": [
            {
                "key": state or "unmatched",
                "label": label,
                "count": counts.get(state, 0),
                "percent": round(counts.get(state, 0) / word_total * 100, 2),
            }
            for state, label in categories
        ],
    }


def progress_chart(history):
    if not history:
        return None

    today = timezone.localdate()
    first_day = history[0]["day"]
    last_day = max(today, history[-1]["day"])
    days = (last_day - first_day).days
    plot_left, plot_right = 55, 740
    plot_top, plot_bottom = 30, 290

    def tick_step(total):
        magnitude = 10 ** max(0, math.floor(math.log10(max(total / 4, 0.25))))
        return math.ceil(total / 4 / magnitude) * magnitude or 1

    word_step = tick_step(history[-1]["word_total"])
    word_max = word_step * 4

    def x_for(day):
        if days == 0:
            return (plot_left + plot_right) / 2
        return plot_left + (day - first_day).days / days * (plot_right - plot_left)

    def y_for(value, maximum):
        return plot_bottom - value / maximum * (plot_bottom - plot_top)

    chart_days = list(history)
    if chart_days[-1]["day"] < last_day:
        chart_days.append({**chart_days[-1], "day": last_day})

    def series(total_key, maximum):
        points = [
            {
                "x": round(x_for(row["day"]), 1),
                "y": round(y_for(row[total_key], maximum), 1),
                "day": row["day"],
                "total": row[total_key],
            }
            for row in chart_days
        ]
        path = f'M {points[0]["x"]} {points[0]["y"]}'
        for point in points[1:]:
            path += f' H {point["x"]} V {point["y"]}'
        return {"path": path, "points": points}

    return {
        "start_day": first_day,
        "end_day": last_day,
        "single_day": days == 0,
        "words": series("word_total", word_max),
        "ticks": [
            {
                "y": round(plot_bottom - i * (plot_bottom - plot_top) / 4, 1),
                "words": i * word_step,
            }
            for i in range(5)
        ],
    }


def practice(request):
    scope = request.GET.get("scope", "all")
    source_id = request.GET.get("source", "")
    lesson_ids = request.GET.getlist("lesson")
    words = words_for_filter(scope, source_id, lesson_ids).prefetch_related("lessons__source")
    return render(request, "lessons/practice.html", {
        "practice_words": [
            {
                "id": word.pk,
                "traditional": word.traditional,
                "pinyin": word.pinyin,
                "english": word.english,
                "lessons": [f"{lesson.source} · {lesson.title}" for lesson in word.lessons.all()],
            }
            for word in words
        ],
        "sources": Source.objects.prefetch_related("lessons"),
        "scope": scope,
        "selected_source": source_id,
        "selected_lessons": lesson_ids,
        "mode": "writing" if request.GET.get("mode") == "writing" else "listening",
    })


@require_POST
def word_sync_anki(request):
    try:
        result = sync_anki_progress()
    except AnkiSyncError as error:
        messages.error(request, str(error))
    else:
        message = f'Refreshed Anki progress for {result["matched"]} words.'
        if result["unmatched"]:
            message += f' {result["unmatched"]} words could not be matched.'
        if result["ambiguous"]:
            message += f' {result["ambiguous"]} ambiguous matches were skipped.'
        messages.success(request, message)
    query = urlencode({
        "scope": request.POST.get("scope", "all"),
        "source": request.POST.get("source", ""),
        "lesson": request.POST.getlist("lesson"),
    }, doseq=True)
    return redirect(f"{reverse('word-list')}?{query}")


def words_for_filter(scope, source_id, lesson_ids):
    words = Word.objects.filter(lessons__isnull=False)
    if scope == "source":
        if not source_id.isdigit():
            return words.none()
        words = words.filter(lessons__source_id=int(source_id))
    elif scope == "lessons":
        valid_ids = [int(value) for value in lesson_ids if value.isdigit()]
        if not valid_ids:
            return words.none()
        words = words.filter(lessons__id__in=valid_ids)
    return words.distinct()


def word_export(request):
    scope = request.GET.get("scope", "all")
    source_id = request.GET.get("source", "")
    lesson_ids = request.GET.getlist("lesson")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    for word in with_anki_context(words_for_filter(scope, source_id, lesson_ids)):
        writer.writerow(word_anki_fields(word))
    response = HttpResponse("\ufeff" + output.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="chinese-words-anki.csv"'
    return response


class LessonImportForm(forms.Form):
    url = forms.URLField(required=False, label="YouTube link")
    audio = forms.FileField(required=False, label="Or an audio file", help_text="MP3, M4A, WAV, or a video file.")
    source = forms.ModelChoiceField(queryset=Source.objects.all(), label="Source", help_text="The lesson will be saved under this source.")
    hint = forms.CharField(
        required=False, label="Names and context (optional)",
        widget=forms.Textarea(attrs={"rows": 2, "lang": "zh-Hant"}),
        help_text="Helps the correction step spell names correctly, for example 哪吒、李靖、陳塘關.",
    )

    def clean(self):
        data = super().clean()
        if bool(data.get("url")) == bool(data.get("audio")):
            raise forms.ValidationError("Give either a YouTube link or an audio file.")
        return data


def lesson_import(request):
    if request.method == "POST":
        form = LessonImportForm(request.POST, request.FILES)
        if form.is_valid():
            data = form.cleaned_data
            job = media_import.create_job(
                source_id=data["source"].pk, url=data["url"], upload=data["audio"], hint=data["hint"].strip(),
            )
            media_import.start_job(job)
            return redirect("lesson-import-status", job_id=job["id"])
    else:
        initial = {}
        if Source.objects.count() == 1:
            initial["source"] = Source.objects.first()
        form = LessonImportForm(initial=initial)
    return render(request, "lessons/lesson_import.html", {"form": form, "jobs": media_import.recent_jobs()})


def _import_job(job_id):
    try:
        return media_import.mark_if_interrupted(media_import.load_job(job_id))
    except KeyError:
        raise Http404("No such import.")


def lesson_import_status(request, job_id):
    job = _import_job(job_id)
    if request.method == "POST" and job["status"] == "done":
        words = job.get("words", [])
        chosen = sorted({int(i) for i in request.POST.getlist("word") if i.isdigit() and int(i) < len(words)})
        media_import.update_job(job, selected=chosen)
        return redirect(f"{reverse('lesson-create')}?import={job['id']}")
    step = media_import.STEPS.get(job["status"], job["status"])
    if request.GET.get("format") == "json":
        return JsonResponse({"status": job["status"], "step": step, "error": job.get("error", "")})
    source = Source.objects.filter(pk=job.get("source_id")).first()
    words = job.get("words", [])
    selected = set(job["selected"] if "selected" in job else media_import.default_selection(words))

    def timed(item):
        return {**item, "time": format_time(item["t"]), "time_url": video_time_url(job.get("url", ""), item["t"])}

    words = [{**timed(word), "index": i, "checked": i in selected} for i, word in enumerate(words)]
    lines = [timed(line) for line in job.get("lines", [])]
    return render(request, "lessons/lesson_import_status.html", {
        "job": job, "step": step, "source": source,
        "steps": [(key, label) for key, label in media_import.STEPS.items() if key not in ("done", "failed")],
        "words": words, "lines": lines,
        "uncertain_count": sum(1 for line in lines if line.get("uncertain")),
    })


def import_prefill(job):
    """Initial lesson form and word rows from a finished import."""
    lesson_initial = {
        "source": job.get("source_id"),
        "title": job.get("title") or job.get("video_title") or job.get("filename", ""),
        "description": job.get("description", ""),
        "source_text": media_import.source_text(job.get("lines", [])),
        "source_text_url": job.get("url", ""),
    }
    words = job.get("words", [])
    rows = [
        {key: words[i][key] for key in ("traditional", "simplified", "pinyin", "english")}
        for i in job.get("selected", []) if i < len(words)
    ]
    return lesson_initial, rows


def lesson_create(request):
    import_job = None
    if request.method == "POST":
        # Line translations come from the import, not the form.
        if request.POST.get("import"):
            try:
                import_job = media_import.load_job(request.POST["import"])
            except KeyError:
                import_job = None
        lesson_form = LessonForm(request.POST)
        entry_formset = LessonWordFormSet(request.POST, prefix="words")
        lesson_valid = lesson_form.is_valid()
        entries_valid = entry_formset.is_valid()
        valid = lesson_valid and entries_valid
        if valid:
            entries = [form for form in entry_formset if form.cleaned_data and not form.cleaned_data.get("DELETE")]
            seen_words = {}
            for form in entries:
                data = form.cleaned_data
                key = (data["traditional"], data["pinyin"])
                word_values = (data["simplified"], data["english"])
                prior = seen_words.get(key)
                existing = Word.objects.filter(traditional=key[0], pinyin=key[1]).first()
                if prior is not None and prior != word_values:
                    form.add_error(None, "This word also appears in another row with different values. " + word_conflict_message(prior, word_values, "other row"))
                    valid = False
                elif existing and (existing.simplified, existing.english) != word_values:
                    form.add_error(None, "A matching word already exists with different values. " + word_conflict_message((existing.simplified, existing.english), word_values, "saved") + " Update that word first, or correct this row.")
                    valid = False
                elif not existing:
                    other_readings = list(
                        Word.objects.filter(traditional=key[0], simplified=data["simplified"])
                        .exclude(pinyin=key[1])
                        .values_list("pinyin", "english")
                    )
                    if other_readings:
                        form.show_new_reading_confirmation = True
                        if not data["confirm_new_reading"]:
                            readings = "; ".join(f"{pinyin} ({english})" for pinyin, english in other_readings)
                            form.add_error(
                                "confirm_new_reading",
                                f"These characters already have a saved reading: {readings}. Check the pinyin, or confirm this is a different reading.",
                            )
                            valid = False
                seen_words[key] = word_values

            # The same word cannot be linked twice to one lesson.
            seen_keys = set()
            for form in entries:
                data = form.cleaned_data
                key = (data["traditional"], data["pinyin"])
                if key in seen_keys:
                    form.add_error(None, "This word appears more than once in the lesson. Keep only one row for it.")
                    valid = False
                seen_keys.add(key)

            if valid:
                with transaction.atomic():
                    lesson = lesson_form.save(commit=False)
                    if import_job:
                        lesson.translations = import_job.get("translations", {})
                    lesson.save()
                    lesson_form.save_m2m()
                    for form in entries:
                        data = form.cleaned_data
                        word, _ = Word.objects.get_or_create(
                            traditional=data["traditional"],
                            pinyin=data["pinyin"],
                            defaults={"simplified": data["simplified"], "english": data["english"]},
                        )
                        lesson.vocabulary.add(word)
                messages.success(request, f'Created “{lesson.title}” with {len(entries)} vocabulary entries.')
                return redirect("lesson-detail", pk=lesson.pk)
    else:
        initial, rows = {}, []
        if Source.objects.count() == 1:
            initial["source"] = Source.objects.first()
        if request.GET.get("import"):
            import_job = _import_job(request.GET["import"])
            if import_job["status"] != "done":
                return redirect("lesson-import-status", job_id=import_job["id"])
            initial, rows = import_prefill(import_job)
        lesson_form = LessonForm(initial=initial)
        entry_formset = LessonWordFormSet(prefix="words", initial=rows)

    return render(request, "lessons/lesson_form.html", {
        "lesson_form": lesson_form,
        "entry_formset": entry_formset,
        "import_job": import_job,
    })


def lesson_edit(request, pk):
    lesson = get_object_or_404(Lesson.objects.prefetch_related("vocabulary"), pk=pk)
    words = list(lesson.vocabulary.all())
    initial = [
        {"traditional": w.traditional, "simplified": w.simplified, "pinyin": w.pinyin, "english": w.english}
        for w in words
    ]
    if request.method == "POST":
        lesson_form = LessonForm(request.POST, instance=lesson)
        entry_formset = LessonWordFormSet(request.POST, prefix="words")
        valid = lesson_form.is_valid() and entry_formset.is_valid()
        entries = [f for f in entry_formset if f.cleaned_data and not f.cleaned_data.get("DELETE")] if valid else []
        seen = set()
        for form in entries:
            data = form.cleaned_data
            key = (data["traditional"], data["pinyin"])
            if key in seen:
                form.add_error(None, "This word appears more than once in the lesson. Keep only one row for it.")
                valid = False
            seen.add(key)
            conflict = Word.objects.filter(traditional=key[0], pinyin=key[1]).first()
            if conflict and conflict not in words and (conflict.simplified, conflict.english) != (data["simplified"], data["english"]):
                form.add_error(None, "A matching word already exists with different values. " + word_conflict_message((conflict.simplified, conflict.english), (data["simplified"], data["english"]), "saved") + " Correct this row or edit that word in its lesson.")
                valid = False
            if not conflict:
                other_readings = list(Word.objects.filter(traditional=key[0], simplified=data["simplified"]).exclude(pinyin=key[1]).values_list("pinyin", "english"))
                if other_readings and not data["confirm_new_reading"]:
                    form.show_new_reading_confirmation = True
                    form.add_error("confirm_new_reading", "These characters already have a saved reading: " + "; ".join(f"{p} ({e})" for p, e in other_readings) + ". Check the pinyin, or confirm this is a different reading.")
                    valid = False
        if valid:
            with transaction.atomic():
                lesson_form.save()
                retained = []
                for form in entries:
                    data = form.cleaned_data
                    word, created = Word.objects.get_or_create(
                        traditional=data["traditional"], pinyin=data["pinyin"],
                        defaults={"simplified": data["simplified"], "english": data["english"]},
                    )
                    if not created and word in words:
                        word.simplified, word.english = data["simplified"], data["english"]
                        word.save(update_fields=("simplified", "english"))
                    retained.append(word)
                lesson.vocabulary.set(retained)
            messages.success(request, f'Updated “{lesson.title}” with {len(retained)} vocabulary entries.')
            return redirect("lesson-detail", pk=lesson.pk)
    else:
        lesson_form = LessonForm(instance=lesson)
        entry_formset = LessonWordFormSet(initial=initial, prefix="words")
    return render(request, "lessons/lesson_form.html", {"lesson": lesson, "lesson_form": lesson_form, "entry_formset": entry_formset})


def source_create(request):
    if request.method == "POST":
        source_form = SourceForm(request.POST)
        if source_form.is_valid():
            source = source_form.save()
            messages.success(request, f'Created source “{source.name}”.')
            return redirect("lesson-create")
    else:
        source_form = SourceForm()

    return render(request, "lessons/source_form.html", {"source_form": source_form})
