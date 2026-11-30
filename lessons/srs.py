"""Spaced repetition: which cards are due, and what an answer does to a card.

Scheduling uses FSRS (the `fsrs` package, the algorithm Anki uses by default).
Every answer is stored as a `Review`; a card's fields are just the result of
replaying its reviews, so `rebuild()` can recompute them at any time (after an
undo or an Anki import, for example).
"""

import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone
from fsrs import Card as FsrsCard
from fsrs import Rating, Scheduler, State

from .models import Lesson, Review, ReviewCard, ReviewSettings, Word

# When nothing else is left, learning steps due this soon are shown early.
LEARN_AHEAD = timedelta(minutes=20)
SKILLS = [value for value, _ in ReviewCard.Skill.choices]
STARTED = (ReviewCard.State.LEARNING, ReviewCard.State.REVIEW, ReviewCard.State.RELEARNING)

_TO_FSRS = {
    ReviewCard.State.NEW: State.Learning,
    ReviewCard.State.LEARNING: State.Learning,
    ReviewCard.State.REVIEW: State.Review,
    ReviewCard.State.RELEARNING: State.Relearning,
}
_FROM_FSRS = {
    State.Learning: ReviewCard.State.LEARNING,
    State.Review: ReviewCard.State.REVIEW,
    State.Relearning: ReviewCard.State.RELEARNING,
}


STEP_RE = re.compile(r"^(\d+(?:\.\d+)?)([mhd])$")
STEP_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def parse_steps(text):
    """"1m 10m 1h" -> [timedelta, ...]. Raises ValueError for anything else."""
    steps = []
    for part in (text or "").replace(",", " ").split():
        match = STEP_RE.match(part.lower())
        if not match or float(match.group(1)) <= 0:
            raise ValueError(f"“{part}” isn’t a step. Write steps like 1m, 10m, 1h or 1d, separated by spaces.")
        steps.append(timedelta(**{STEP_UNITS[match.group(2)]: float(match.group(1))}))
    if len(steps) > 8:
        raise ValueError("Use at most 8 steps.")
    return steps


_SCHEDULERS = {}


def scheduler(settings=None):
    """An FSRS scheduler for the current review settings (cached per settings)."""
    settings = settings or ReviewSettings.current()
    key = (settings.desired_retention, settings.learning_steps, settings.relearning_steps, settings.maximum_interval_days)
    if key not in _SCHEDULERS:
        _SCHEDULERS[key] = Scheduler(
            desired_retention=settings.desired_retention,
            learning_steps=tuple(parse_steps(settings.learning_steps)),
            relearning_steps=tuple(parse_steps(settings.relearning_steps)),
            maximum_interval=settings.maximum_interval_days,
            enable_fuzzing=False,
        )
    return _SCHEDULERS[key]


def day_bounds(now=None):
    """Start and end of the local day containing `now`."""
    now = now or timezone.now()
    day = timezone.localtime(now).date()
    start = timezone.make_aware(datetime.combine(day, time.min))
    return start, start + timedelta(days=1)


def to_fsrs(card, now):
    if card.state == ReviewCard.State.NEW:
        return FsrsCard(card_id=card.pk or 1, state=State.Learning, step=0, due=now)
    return FsrsCard(
        card_id=card.pk or 1,
        state=_TO_FSRS[card.state],
        step=card.step,
        stability=card.stability,
        difficulty=card.difficulty,
        due=card.due or now,
        last_review=card.last_review,
    )


def _apply(card, scheduled):
    card.state = _FROM_FSRS[scheduled.state]
    card.step = scheduled.step
    card.stability = scheduled.stability
    card.difficulty = scheduled.difficulty
    card.due = scheduled.due
    card.last_review = scheduled.last_review


def _reset(card):
    card.state = ReviewCard.State.NEW
    card.step = card.stability = card.difficulty = card.due = card.last_review = None


def review(card, rating, *, when=None, duration_ms=None, note="", origin=Review.Origin.SITE):
    """Record an answer and reschedule the card."""
    when = when or timezone.now()
    scheduled, _ = scheduler().review_card(to_fsrs(card, when), Rating(int(rating)), when)
    with transaction.atomic():
        _apply(card, scheduled)
        card.save()
        return Review.objects.create(
            card=card, rating=int(rating), reviewed_at=when,
            duration_ms=duration_ms, note=note[:200], origin=origin,
        )


def rebuild(card, active=None):
    """Recompute a card's schedule from its full review history."""
    active = active or scheduler()
    _reset(card)
    for past in card.reviews.order_by("reviewed_at", "id"):
        scheduled, _ = active.review_card(to_fsrs(card, past.reviewed_at), Rating(past.rating), past.reviewed_at)
        _apply(card, scheduled)
    card.save()
    return card


def undo_last():
    """Remove the most recent answer given on this site and rebuild its card."""
    last = Review.objects.filter(origin=Review.Origin.SITE).select_related("card").order_by("-reviewed_at", "-id").first()
    if last is None:
        return None
    card = last.card
    with transaction.atomic():
        last.delete()
        rebuild(card)
    return card


def preview(card, now=None):
    """When the card would next be due for each rating."""
    now = now or timezone.now()
    current = to_fsrs(card, now)
    active = scheduler()
    return {
        rating.value: active.review_card(current, rating, now)[0].due - now
        for rating in Rating
    }


def interval_label(delta):
    seconds = max(0, delta.total_seconds())
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} min"
    if seconds < 86400:
        return f"{round(seconds / 3600)} h"
    days = round(seconds / 86400)
    if days < 60:
        return f"{days} day{'s' if days != 1 else ''}"
    if days < 365:
        return f"{round(days / 30)} months"
    return f"{days / 365:.1f} years"


def rebuild_all():
    """Reschedule every card that has answers, using the current settings."""
    active = scheduler()
    cards = ReviewCard.objects.filter(reviews__isnull=False).distinct()
    with transaction.atomic():
        for card in cards:
            rebuild(card, active)
    return cards.count()


def ensure_cards():
    """Give every lesson word one card per skill. Safe to call often."""
    word_ids = set(Word.objects.filter(lessons__isnull=False).values_list("id", flat=True))
    existing = set(ReviewCard.objects.values_list("word_id", "skill"))
    missing = [
        ReviewCard(word_id=word_id, skill=skill)
        for word_id in word_ids for skill in SKILLS
        if (word_id, skill) not in existing
    ]
    ReviewCard.objects.bulk_create(missing, ignore_conflicts=True)
    return len(missing)


def queue(now=None, skills=None, limit_new=True):
    """Cards to review now, in order: learning steps, due reviews, then new cards.

    - Reviews count as due for the whole local day; learning steps only once
      their few minutes have passed (or within LEARN_AHEAD when nothing else is left).
    - New cards are capped per day across skills, and started cards by the
      optional daily review limit (most overdue first); both come from
      ReviewSettings. A word's writing and listening cards only start after its
      recognition card has. Skills switched off in the settings are skipped.
    - Only one skill per word is shown per day ("burying siblings"), so seeing
      電腦 for recognition does not give away its writing card.
    """
    now = now or timezone.now()
    start, end = day_bounds(now)
    settings = ReviewSettings.current()
    enabled = settings.enabled_skills
    skills = [skill for skill in (skills or enabled) if skill in enabled]
    cards = list(
        ReviewCard.objects.filter(suspended=False, skill__in=skills, word__lessons__isnull=False)
        .select_related("word").distinct()
    )
    today = Review.objects.filter(reviewed_at__gte=start, reviewed_at__lt=end).values_list("card_id", "card__word_id")
    word_cards_today = defaultdict(set)
    for card_id, word_id in today:
        word_cards_today[word_id].add(card_id)
    first_reviews = Review.objects.filter(card__in=[c.pk for c in cards]).values_list("card_id", "reviewed_at").order_by("reviewed_at")
    first_seen = {}
    for card_id, reviewed_at in first_reviews:
        first_seen.setdefault(card_id, reviewed_at)
    new_today = sum(1 for seen in first_seen.values() if start <= seen < end)
    # Started cards answered today, for the daily review limit (learning steps excluded).
    answered_today = {card_id for card_id, _ in today}
    reviewed_today = sum(1 for card in cards if card.pk in answered_today and first_seen.get(card.pk, now) < start)
    started_recognition = set(
        ReviewCard.objects.filter(skill=ReviewCard.Skill.RECOGNITION).exclude(state=ReviewCard.State.NEW).values_list("word_id", flat=True)
    )

    learning = sorted((c for c in cards if c.state in (ReviewCard.State.LEARNING, ReviewCard.State.RELEARNING)), key=lambda c: c.due)
    reviews = sorted((c for c in cards if c.state == ReviewCard.State.REVIEW and c.due < end), key=lambda c: c.due)
    new = [
        c for c in cards if c.state == ReviewCard.State.NEW
        and (c.skill == ReviewCard.Skill.RECOGNITION or c.word_id in started_recognition)
    ]
    newest_lesson = dict(
        Lesson.objects.filter(vocabulary__in={c.word_id for c in new}).values_list("vocabulary", "created_at").order_by("created_at")
    )
    by_skill = defaultdict(list)
    for card in sorted(new, key=lambda c: (newest_lesson.get(c.word_id) or now, c.word_id), reverse=True):
        by_skill[card.skill].append(card)
    interleaved = []
    while any(by_skill.values()):
        for skill in SKILLS:
            if by_skill[skill]:
                interleaved.append(by_skill[skill].pop(0))

    picked, used_words = [], {}
    later = []

    def allowed(card):
        others_today = word_cards_today.get(card.word_id, set()) - {card.pk}
        return not others_today and used_words.get(card.word_id, card.pk) == card.pk

    for card in learning:
        if not allowed(card):
            continue
        if card.due <= now:
            picked.append(card)
            used_words[card.word_id] = card.pk
        else:
            later.append(card)
    review_cap = settings.max_reviews_per_day
    remaining_reviews = max(0, review_cap - reviewed_today) if review_cap else len(reviews)
    held_back = 0
    for card in reviews:
        if not allowed(card):
            continue
        if remaining_reviews <= 0:
            held_back += 1
            continue
        picked.append(card)
        used_words[card.word_id] = card.pk
        remaining_reviews -= 1
    remaining_new = max(0, settings.new_cards_per_day - new_today) if limit_new else len(interleaved)
    for card in interleaved:
        if remaining_new <= 0:
            break
        if allowed(card):
            picked.append(card)
            used_words[card.word_id] = card.pk
            remaining_new -= 1
    if not picked:
        picked = [card for card in later if card.due <= now + LEARN_AHEAD][:1]
    return {"cards": picked, "later": later, "new_today": new_today, "held_back": held_back}


def counts(cards):
    by_skill = Counter(card.skill for card in cards)
    return {
        "total": len(cards),
        "new": sum(1 for card in cards if card.state == ReviewCard.State.NEW),
        "due": sum(1 for card in cards if card.state != ReviewCard.State.NEW),
        **{skill: by_skill.get(skill, 0) for skill in SKILLS},
    }


def recognition_states():
    """word_id -> recognition card state, for highlighting and filters."""
    return dict(ReviewCard.objects.filter(skill=ReviewCard.Skill.RECOGNITION).values_list("word_id", "state"))


def forecast(days=7, now=None):
    """How many reviews fall due on each of the next few days."""
    start, _ = day_bounds(now)
    due = ReviewCard.objects.filter(suspended=False, due__isnull=False, state__in=STARTED, due__lt=start + timedelta(days=days))
    totals = Counter()
    for when in due.values_list("due", flat=True):
        offset = max(0, (timezone.localtime(when).date() - timezone.localtime(start).date()).days)
        totals[offset] += 1
    return [{"day": timezone.localtime(start + timedelta(days=i)).date(), "count": totals.get(i, 0)} for i in range(days)]
