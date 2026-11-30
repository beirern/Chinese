from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import srs
from .models import AnkiProgress, Lesson, Review, ReviewCard, Source, Word


def make_words(count, lesson=None):
    source = Source.objects.get_or_create(name="Book")[0]
    lesson = lesson or Lesson.objects.create(source=source, title=f"Lesson {Lesson.objects.count()}", description="")
    words = [
        Word.objects.create(traditional=f"字{i}{lesson.pk}", simplified=f"字{i}{lesson.pk}", pinyin=f"zì{i}", english=f"word {i}")
        for i in range(count)
    ]
    lesson.vocabulary.add(*words)
    return words


def card(word, skill=ReviewCard.Skill.RECOGNITION):
    return ReviewCard.objects.get(word=word, skill=skill)


class SchedulingTests(TestCase):
    def test_every_lesson_word_gets_one_card_per_skill_once(self):
        make_words(2)
        Word.objects.create(traditional="外", simplified="外", pinyin="wài", english="not in a lesson")
        self.assertEqual(srs.ensure_cards(), 6)
        self.assertEqual(srs.ensure_cards(), 0)
        self.assertEqual(ReviewCard.objects.count(), 6)

    def test_answer_schedules_logs_and_rebuild_matches(self):
        word, = make_words(1)
        srs.ensure_cards()
        recognition = card(word)
        now = timezone.now()
        srs.review(recognition, Review.Rating.GOOD, when=now, duration_ms=1500)
        self.assertEqual(recognition.state, ReviewCard.State.LEARNING)
        self.assertAlmostEqual((recognition.due - now).total_seconds(), 600, delta=5)
        srs.review(recognition, Review.Rating.GOOD, when=now + timedelta(minutes=11))
        self.assertEqual(recognition.state, ReviewCard.State.REVIEW)
        saved = (recognition.state, recognition.due, recognition.stability)
        srs.rebuild(recognition)
        self.assertEqual((recognition.state, recognition.due, recognition.stability), saved)
        self.assertEqual(Review.objects.count(), 2)

    def test_undo_removes_last_answer_and_restores_schedule(self):
        word, = make_words(1)
        srs.ensure_cards()
        recognition = card(word)
        srs.review(recognition, Review.Rating.AGAIN)
        srs.undo_last()
        recognition.refresh_from_db()
        self.assertEqual(recognition.state, ReviewCard.State.NEW)
        self.assertFalse(Review.objects.exists())

    def test_new_cards_are_capped_and_writing_waits_for_recognition(self):
        words = make_words(13)
        srs.ensure_cards()
        cards = srs.queue()["cards"]
        self.assertEqual(len(cards), 10)
        self.assertEqual({c.skill for c in cards}, {ReviewCard.Skill.RECOGNITION})
        started = card(words[0])
        srs.review(started, Review.Rating.EASY, when=timezone.now() - timedelta(days=3))
        writing_ids = {c.pk for c in srs.queue(skills=["writing"])["cards"]}
        self.assertEqual(writing_ids, {card(words[0], "writing").pk})

    def test_only_one_skill_per_word_each_day(self):
        word, = make_words(1)
        srs.ensure_cards()
        past = timezone.now() - timedelta(days=30)
        for skill in srs.SKILLS:
            c = card(word, skill)
            srs.review(c, Review.Rating.EASY, when=past)
            c.due = timezone.now() - timedelta(hours=1)
            c.save()
        self.assertEqual(len(srs.queue()["cards"]), 1)
        srs.review(srs.queue()["cards"][0], Review.Rating.GOOD)
        self.assertEqual(srs.queue()["cards"], [])

    def test_interval_labels(self):
        self.assertEqual(srs.interval_label(timedelta(minutes=10)), "10 min")
        self.assertEqual(srs.interval_label(timedelta(days=1)), "1 day")
        self.assertEqual(srs.interval_label(timedelta(days=12)), "12 days")
        self.assertEqual(srs.interval_label(timedelta(days=90)), "3 months")


class ReviewPageTests(TestCase):
    def setUp(self):
        self.word, = make_words(1)

    def test_session_shows_card_records_answer_and_finishes(self):
        response = self.client.get(reverse("review"))
        self.assertContains(response, 'data-skill="recognition"')
        self.assertContains(response, self.word.traditional)
        recognition = card(self.word)
        response = self.client.post(reverse("review-answer", args=[recognition.pk]), {"rating": "4", "duration_ms": "2400"})
        self.assertRedirects(response, reverse("review"), fetch_redirect_response=False)
        review = Review.objects.get()
        self.assertEqual((review.rating, review.duration_ms, review.origin), (4, 2400, "site"))
        response = self.client.get(reverse("review"))
        self.assertContains(response, "Done for today")  # Easy skips learning steps

    def test_learning_step_comes_back_early_when_nothing_else_is_left(self):
        recognition = (self.client.get(reverse("review")), card(self.word))[1]
        self.client.post(reverse("review-answer", args=[recognition.pk]), {"rating": "3"})
        self.assertContains(self.client.get(reverse("review")), 'data-skill="recognition"')

    def test_bad_rating_is_rejected_and_skill_filter_is_kept(self):
        self.client.get(reverse("review"))
        url = reverse("review-answer", args=[card(self.word).pk])
        response = self.client.post(url, {"rating": "9", "skill": "writing"})
        self.assertRedirects(response, reverse("review") + "?skill=writing", fetch_redirect_response=False)
        self.assertFalse(Review.objects.exists())

    def test_writing_card_and_undo(self):
        srs.ensure_cards()
        srs.review(card(self.word), Review.Rating.EASY, when=timezone.now() - timedelta(days=2))
        response = self.client.get(reverse("review") + "?skill=writing")
        self.assertContains(response, 'data-skill="writing"')
        self.assertContains(response, "word 0")
        writing = card(self.word, "writing")
        self.client.post(reverse("review-answer", args=[writing.pk]), {"rating": "2", "note": "1 stroke mistake", "skill": "writing"})
        self.assertEqual(Review.objects.latest("id").note, "1 stroke mistake")
        self.client.post(reverse("review-undo"))
        writing.refresh_from_db()
        self.assertEqual(writing.state, ReviewCard.State.NEW)

    def test_suspending_a_skill_removes_it_from_review(self):
        srs.ensure_cards()
        recognition = card(self.word)
        self.client.post(reverse("card-toggle", args=[recognition.pk]))
        recognition.refresh_from_db()
        self.assertTrue(recognition.suspended)
        self.assertEqual(srs.queue()["cards"], [])
        self.assertContains(self.client.get(reverse("word-detail", args=[self.word.pk])), "Resume")

    def test_today_and_progress_show_review_counts(self):
        self.assertContains(self.client.get(reverse("home")), "Start review")
        self.assertContains(self.client.get(reverse("progress")), "Cards by skill")


class AnkiImportTests(TestCase):
    def setUp(self):
        self.word, = make_words(1)
        AnkiProgress.objects.create(word=self.word, card_id=42, state=AnkiProgress.State.REVIEWING, synced_at=timezone.now())
        day = datetime(2026, 10, 1, tzinfo=UTC)
        self.history = {"42": [
            {"id": int(day.timestamp() * 1000), "ease": 3, "time": 4000},
            {"id": int((day + timedelta(days=1)).timestamp() * 1000), "ease": 0, "time": 0},
            {"id": int((day + timedelta(days=2)).timestamp() * 1000), "ease": 3, "time": 2000},
        ]}

    @patch("lessons.management.commands.import_anki_reviews.anki_request")
    def test_import_replays_history_and_can_run_again(self, request):
        request.return_value = self.history
        call_command("import_anki_reviews", "--no-sync", stdout=open("/dev/null", "w"))
        call_command("import_anki_reviews", "--no-sync", stdout=open("/dev/null", "w"))
        recognition = card(self.word)
        self.assertEqual(recognition.reviews.filter(origin="anki").count(), 2)
        self.assertEqual(recognition.state, ReviewCard.State.REVIEW)
        self.assertEqual(recognition.last_review, datetime(2026, 10, 3, tzinfo=UTC))
        self.assertEqual(card(self.word, "writing").state, ReviewCard.State.NEW)


class ScriptToggleTests(TestCase):
    def test_simplified_text_is_converted_for_reading_and_kept_as_published(self):
        source = Source.objects.create(name="Little Fox", kind=Source.Kind.VIDEO)
        pig = Word.objects.create(traditional="豬", simplified="猪", pinyin="zhū", english="pig")
        lesson = Lesson.objects.create(source=source, title="Pigs", description="", source_text="他们有三只小猪。")
        lesson.vocabulary.add(pig)
        response = self.client.get(reverse("lesson-detail", args=[lesson.pk]))
        self.assertContains(response, "他們有三隻小")
        self.assertContains(response, "Converted automatically")
        response = self.client.get(reverse("lesson-detail", args=[lesson.pk]) + "?script=simplified")
        self.assertContains(response, "他们有三只小")
        self.assertContains(response, "As published")
        lesson.refresh_from_db()
        self.assertEqual(lesson.source_text, "他们有三只小猪。")


class ReviewSettingsTests(TestCase):
    def setUp(self):
        self.words = make_words(4)
        srs.ensure_cards()
        past = timezone.now() - timedelta(days=40)
        for word in self.words:
            srs.review(card(word), Review.Rating.GOOD, when=past)
            srs.review(card(word), Review.Rating.GOOD, when=past + timedelta(minutes=11))

    def save(self, **changes):
        data = {
            "new_cards_per_day": 10, "max_reviews_per_day": 0, "desired_retention": 0.9,
            "learning_steps": "1m 10m", "relearning_steps": "10m", "maximum_interval_days": 36500,
            "recognition_enabled": "on", "writing_enabled": "on", "listening_enabled": "on",
        }
        data.update(changes)
        return self.client.post(reverse("review-settings"), {k: v for k, v in data.items() if v is not None})

    def test_daily_review_limit_holds_back_the_rest(self):
        self.assertEqual(len(srs.queue(skills=["recognition"])["cards"]), 4)
        self.save(max_reviews_per_day=3)
        result = srs.queue(skills=["recognition"])
        self.assertEqual((len(result["cards"]), result["held_back"]), (3, 1))
        srs.review(result["cards"][0], Review.Rating.GOOD)
        self.assertEqual(len(srs.queue(skills=["recognition"])["cards"]), 2)

    def test_new_card_limit_and_skills_come_from_settings(self):
        self.save(new_cards_per_day=0, writing_enabled=None, listening_enabled=None, max_reviews_per_day=0)
        self.assertEqual({c.skill for c in srs.queue()["cards"]}, {"recognition"})
        self.save(new_cards_per_day=2, recognition_enabled=None, listening_enabled=None)
        cards = srs.queue()["cards"]
        self.assertEqual((len(cards), {c.skill for c in cards}), (2, {"writing"}))

    def test_steps_are_validated_and_one_skill_must_stay_on(self):
        response = self.save(learning_steps="1 minute")
        self.assertContains(response, "isn’t a step")
        response = self.save(recognition_enabled=None, writing_enabled=None, listening_enabled=None)
        self.assertContains(response, "Keep at least one skill switched on")
        self.assertEqual(srs.parse_steps("1m 2.5h 1d"), [timedelta(minutes=1), timedelta(hours=2.5), timedelta(days=1)])

    def test_lower_retention_reschedules_studied_cards_further_out(self):
        before = card(self.words[0]).due
        self.save(desired_retention=0.8, reschedule="on")
        self.assertGreater(card(self.words[0]).due, before)
        self.save(desired_retention=0.9)  # without reschedule nothing moves
        self.assertGreater(card(self.words[0]).due, before)
        self.assertContains(self.client.get(reverse("review-settings")), "due by tonight")
