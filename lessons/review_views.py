"""The daily review session and per-card controls."""

from collections import Counter
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import srs
from .models import Review, ReviewCard, ReviewSettings
from .transcripts import HAN_RE, Matcher, corpus_sentences, examples_for, highlight
from .reading_views import all_words, text_lessons


def selected_skills(request):
    skills = [skill for skill in request.GET.getlist("skill") or request.POST.getlist("skill") if skill in srs.SKILLS]
    return skills or None


def review_url(skills):
    url = reverse("review")
    return f"{url}?{urlencode({'skill': skills}, doseq=True)}" if skills else url


def written_form(word):
    """The form to write or say: the first of "哪裡/哪兒"-style alternatives."""
    return word.traditional.split("/")[0].strip()


def review(request):
    srs.ensure_cards()
    skills = selected_skills(request)
    now = timezone.now()
    result = srs.queue(now, skills)
    cards = result["cards"]
    start, end = srs.day_bounds(now)
    done_today = Review.objects.filter(reviewed_at__gte=start, reviewed_at__lt=end, origin=Review.Origin.SITE)
    if not cards:
        return review_done(request, done_today, result["later"], skills)

    card = cards[0]
    word = card.word
    remaining = srs.counts(cards)
    previews = srs.preview(card, now)
    example = None
    if card.skill == ReviewCard.Skill.RECOGNITION:
        matcher = Matcher(all_words())
        found = examples_for(word.pk, corpus_sentences(text_lessons(), matcher), limit=1)
        if found:
            example = {"sentence": found[0], "pieces": highlight(found[0], word, matcher)}
    done_count = done_today.values("card").distinct().count()
    return render(request, "lessons/review.html", {
        "card": card,
        "word": word,
        "form": written_form(word),
        "characters": [char for char in written_form(word) if HAN_RE.match(char)],
        "remaining": remaining,
        "done_count": done_count,
        "progress_percent": round(done_count / (done_count + remaining["total"]) * 100) if done_count + remaining["total"] else 0,
        "grades": [
            {"value": value, "label": label, "interval": srs.interval_label(previews[value])}
            for value, label in Review.Rating.choices
        ],
        "example": example,
        "lessons": word.lessons.all()[:3],
        "skills": skills or [],
        "skill_query": urlencode({"skill": skills or []}, doseq=True),
        "can_undo": done_today.exists(),
        "last_seen": card.last_review,
    })


def review_done(request, done_today, later, skills):
    reviews = list(done_today.select_related("card__word"))
    ratings = Counter(r.rating for r in reviews)
    per_skill = []
    for value, label in ReviewCard.Skill.choices:
        firsts = {}
        for r in reviews:
            if r.card.skill == value:
                firsts.setdefault(r.card_id, r.rating)
        if firsts:
            correct = sum(1 for rating in firsts.values() if rating > Review.Rating.AGAIN)
            per_skill.append({"label": label, "cards": len(firsts), "percent": round(correct / len(firsts) * 100)})
    missed, seen = [], set()
    for r in reviews:
        if r.rating == Review.Rating.AGAIN and r.card_id not in seen:
            seen.add(r.card_id)
            missed.append(r.card)
    next_learning = min((card.due for card in later), default=None)
    total_ms = done_today.aggregate(total=Sum("duration_ms"))["total"] or 0
    forecast = srs.forecast(days=2)
    return render(request, "lessons/review_done.html", {
        "reviewed": len({r.card_id for r in reviews}),
        "answers": len(reviews),
        "minutes": round(total_ms / 60000),
        "ratings": [(label, ratings.get(value, 0), label.lower()) for value, label in Review.Rating.choices],
        "per_skill": per_skill,
        "missed": missed,
        "next_learning": next_learning,
        "later_count": len(later),
        "tomorrow": forecast[1]["count"] if len(forecast) > 1 else 0,
        "skills": skills or [],
        "missed_query": urlencode({"scope": "lessons", "lesson": sorted({l.pk for c in missed for l in c.word.lessons.all()})}, doseq=True),
    })


@require_POST
def review_answer(request, card_id):
    card = get_object_or_404(ReviewCard.objects.select_related("word"), pk=card_id, suspended=False)
    skills = selected_skills(request)
    try:
        rating = int(request.POST.get("rating", ""))
    except ValueError:
        rating = 0
    if rating not in Review.Rating.values:
        messages.error(request, "Choose Again, Hard, Good or Easy.")
        return redirect(review_url(skills))
    try:
        duration = min(max(int(request.POST.get("duration_ms", "")), 0), 30 * 60 * 1000)
    except ValueError:
        duration = None
    srs.review(card, rating, duration_ms=duration, note=request.POST.get("note", "").strip())
    return redirect(review_url(skills))


@require_POST
def review_undo(request):
    card = srs.undo_last()
    if card:
        messages.success(request, f"Undid your last answer for {card.word.traditional} ({card.get_skill_display().lower()}).")
    return redirect(review_url(selected_skills(request)))


@require_POST
def card_toggle(request, card_id):
    card = get_object_or_404(ReviewCard.objects.select_related("word"), pk=card_id)
    card.suspended = not card.suspended
    card.save(update_fields=["suspended"])
    state = "suspended" if card.suspended else "back in review"
    messages.success(request, f"{card.get_skill_display()} for {card.word.traditional} is {state}.")
    return redirect("word-detail", pk=card.word_id)


SCHEDULE_FIELDS = {"desired_retention", "learning_steps", "relearning_steps", "maximum_interval_days"}


class ReviewSettingsForm(forms.ModelForm):
    reschedule = forms.BooleanField(
        required=False, initial=True,
        label="Reschedule cards I’ve already studied with the new retention, steps and maximum interval",
    )

    class Meta:
        model = ReviewSettings
        exclude = ("updated_at",)
        widgets = {
            "desired_retention": forms.NumberInput(attrs={"step": "0.01", "min": "0.7", "max": "0.97"}),
        }

    def clean(self):
        cleaned = super().clean()
        if not any(cleaned.get(f"{skill}_enabled") for skill in srs.SKILLS):
            raise forms.ValidationError("Keep at least one skill switched on.")
        return cleaned


def review_settings(request):
    settings = ReviewSettings.current()
    form = ReviewSettingsForm(request.POST or None, instance=settings)
    if request.method == "POST" and form.is_valid():
        form.save()
        message = "Review settings saved."
        if form.cleaned_data["reschedule"] and SCHEDULE_FIELDS & set(form.changed_data):
            count = srs.rebuild_all()
            message += f" Rescheduled {count} studied card{'s' if count != 1 else ''}."
        messages.success(request, message)
        return redirect("review-settings")

    _, end = srs.day_bounds()
    backlog = ReviewCard.objects.filter(
        suspended=False, skill__in=settings.enabled_skills, state=ReviewCard.State.REVIEW, due__lt=end,
        word__lessons__isnull=False,
    ).distinct().count()
    cap = settings.max_reviews_per_day
    return render(request, "lessons/review_settings.html", {
        "form": form,
        "settings": settings,
        "backlog": backlog,
        "days_to_clear": -(-backlog // cap) if cap else None,
        "forecast": with_heights(srs.forecast(days=14)),
    })


def with_heights(days):
    peak = max((day["count"] for day in days), default=0) or 1
    return [{**day, "height": round(day["count"] / peak * 100)} for day in days]
