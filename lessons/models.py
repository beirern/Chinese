from django.db import models
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils import timezone


def validate_journal_help(value):
    if not isinstance(value, list) or any(item not in ("google_translate", "pleco") for item in value):
        raise ValidationError("Select Google Translate, Pleco, or both.")


class JournalEntry(models.Model):
    class HelpUsed(models.TextChoices):
        GOOGLE_TRANSLATE = "google_translate", "Google Translate"
        PLECO = "pleco", "Pleco"

    title = models.CharField(max_length=200, blank=True)
    text = models.TextField(verbose_name="Chinese writing")
    english_note = models.TextField(blank=True, verbose_name="What I was trying to say in English")
    help_used = models.JSONField(default=list, blank=True, validators=[validate_journal_help])
    written_on = models.DateField(default=timezone.localdate, verbose_name="Writing date")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-written_on", "-created_at", "-id")
        verbose_name_plural = "journal entries"

    def __str__(self):
        return f"{self.written_on}: {self.title or self.text[:60]}"

    @property
    def help_used_labels(self):
        return [label for value, label in self.HelpUsed.choices if value in self.help_used]


class Word(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    traditional = models.CharField(max_length=100, help_text="Traditional Chinese form; used as the primary display form.")
    simplified = models.CharField(max_length=100)
    pinyin = models.CharField(
        max_length=200,
        help_text="Use tone marks and spaces between words, keeping syllables within a word together (for example, shénme shíhòu).",
    )
    english = models.CharField(max_length=255, verbose_name="English translation")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("traditional", "pinyin"), name="unique_word_traditional_pinyin"),
        ]
        ordering = ("traditional", "pinyin")

    def __str__(self):
        return f"{self.traditional} ({self.pinyin})"


class AnkiProgress(models.Model):
    class State(models.TextChoices):
        NEW = "new", "New"
        LEARNING = "learning", "Learning"
        REVIEWING = "reviewing", "Reviewing"
        RELEARNING = "relearning", "Relearning"
        SUSPENDED = "suspended", "Suspended"

    word = models.OneToOneField(Word, on_delete=models.CASCADE, related_name="anki_progress")
    card_id = models.BigIntegerField(unique=True)
    state = models.CharField(max_length=20, choices=State.choices)
    interval_days = models.PositiveIntegerField(default=0)
    again_count = models.PositiveIntegerField(default=0)
    hard_count = models.PositiveIntegerField(default=0)
    good_count = models.PositiveIntegerField(default=0)
    easy_count = models.PositiveIntegerField(default=0)
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    synced_at = models.DateTimeField()

    @property
    def answer_count(self):
        return self.again_count + self.hard_count + self.good_count + self.easy_count

    def __str__(self):
        return f"{self.word}: {self.get_state_display()}"


class Source(models.Model):
    class Kind(models.TextChoices):
        BOOK = "book", "Book"
        TEXTBOOK = "textbook", "Textbook"
        VIDEO = "video", "Video"
        SONG = "song", "Song"
        OTHER = "other", "Other"

    name = models.CharField(max_length=200, verbose_name="Title or name")
    creator = models.CharField(max_length=200, blank=True, verbose_name="Author or creator")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OTHER)
    url = models.URLField(blank=True, help_text="Optional link to the book, video, or other original material.")

    class Meta:
        ordering = ("name", "creator", "id")

    def __str__(self):
        return f"{self.name} — {self.creator}" if self.creator else self.name


class Lesson(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    source = models.ForeignKey(Source, on_delete=models.PROTECT, related_name="lessons")
    title = models.CharField(max_length=200)
    description = models.TextField(help_text="Describe the lesson's setting or context.")
    source_text = models.TextField(
        blank=True,
        verbose_name="Full text",
        help_text="Optional original lyrics, transcript, dialogue, or reading passage. Preserve the published wording and characters.",
    )
    source_text_url = models.URLField(
        blank=True,
        verbose_name="Full text source URL",
        help_text="Optional link to the page where this text was obtained.",
    )
    vocabulary = models.ManyToManyField(Word, related_name="lessons", blank=True)
    translations = models.JSONField(
        default=dict,
        blank=True,
        help_text="English for timestamped lines, keyed by each line's start time as written (mm:ss.s).",
    )

    class Meta:
        ordering = ("source__name", "title")
        constraints = [
            models.UniqueConstraint(fields=("source", "title"), name="unique_lesson_title_per_source"),
        ]

    def __str__(self):
        return self.title


class Sentence(models.Model):
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="sentences")
    text = models.TextField()
    words = models.ManyToManyField(Word, related_name="sentences", blank=True)

    class Meta:
        ordering = ("lesson", "id")

    def __str__(self):
        return self.text[:80]


class ReviewCard(models.Model):
    """One skill of one word, scheduled by FSRS (see lessons/srs.py)."""

    class Skill(models.TextChoices):
        RECOGNITION = "recognition", "Recognition"
        WRITING = "writing", "Writing"
        LISTENING = "listening", "Listening"

    class State(models.TextChoices):
        NEW = "new", "New"
        LEARNING = "learning", "Learning"
        REVIEW = "review", "Reviewing"
        RELEARNING = "relearning", "Relearning"

    word = models.ForeignKey(Word, on_delete=models.CASCADE, related_name="review_cards")
    skill = models.CharField(max_length=20, choices=Skill.choices)
    state = models.CharField(max_length=20, choices=State.choices, default=State.NEW)
    step = models.PositiveSmallIntegerField(null=True, blank=True)
    stability = models.FloatField(null=True, blank=True)
    difficulty = models.FloatField(null=True, blank=True)
    due = models.DateTimeField(null=True, blank=True)
    last_review = models.DateTimeField(null=True, blank=True)
    suspended = models.BooleanField(default=False, help_text="Suspended cards are never shown in review.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("word", "skill"), name="unique_review_card_per_skill"),
        ]
        indexes = [models.Index(fields=("state", "due"))]
        ordering = ("word", "skill")

    def __str__(self):
        return f"{self.word.traditional} · {self.get_skill_display()}"


class Review(models.Model):
    """One answer to a card. The log is the source of truth: a card's schedule
    can always be rebuilt by replaying its reviews in order."""

    class Rating(models.IntegerChoices):
        AGAIN = 1, "Again"
        HARD = 2, "Hard"
        GOOD = 3, "Good"
        EASY = 4, "Easy"

    class Origin(models.TextChoices):
        SITE = "site", "This site"
        ANKI = "anki", "Imported from Anki"

    card = models.ForeignKey(ReviewCard, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField(choices=Rating.choices)
    reviewed_at = models.DateTimeField()
    duration_ms = models.PositiveIntegerField(null=True, blank=True)
    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.SITE)
    note = models.CharField(max_length=200, blank=True, help_text="For example, the number of stroke mistakes.")

    class Meta:
        ordering = ("reviewed_at", "id")
        indexes = [models.Index(fields=("reviewed_at",))]

    def __str__(self):
        return f"{self.card}: {self.get_rating_display()} at {self.reviewed_at:%Y-%m-%d %H:%M}"


def validate_steps(value):
    from .srs import parse_steps

    try:
        parse_steps(value)
    except ValueError as error:
        raise ValidationError(str(error)) from error


class ReviewSettings(models.Model):
    """The site's review settings. There is only ever one row (see `current()`)."""

    new_cards_per_day = models.PositiveSmallIntegerField(
        default=10, help_text="New cards introduced per day, across all skills. 0 pauses new cards.",
    )
    max_reviews_per_day = models.PositiveSmallIntegerField(
        default=0, help_text="Most already-started cards to review per day. 0 means no limit. Learning steps are never capped.",
    )
    desired_retention = models.FloatField(
        default=0.9,
        validators=[MinValueValidator(0.7), MaxValueValidator(0.97)],
        help_text="The chance of still remembering a card when it comes due. Lower means longer gaps and fewer reviews.",
    )
    learning_steps = models.CharField(
        max_length=100, default="1m 10m", validators=[validate_steps],
        help_text="Gaps before a new card graduates, such as “1m 10m” or “10m 1h”. Use m, h or d.",
    )
    relearning_steps = models.CharField(
        max_length=100, default="10m", blank=True, validators=[validate_steps],
        help_text="Gaps after you forget a card. Leave empty to go straight back to reviews.",
    )
    maximum_interval_days = models.PositiveIntegerField(
        default=36500, validators=[MinValueValidator(1)], help_text="Longest gap between reviews, in days.",
    )
    recognition_enabled = models.BooleanField(default=True, verbose_name="Recognition")
    writing_enabled = models.BooleanField(default=True, verbose_name="Writing")
    listening_enabled = models.BooleanField(default=True, verbose_name="Listening")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "review settings"

    def __str__(self):
        return "Review settings"

    @classmethod
    def current(cls):
        settings, _ = cls.objects.get_or_create(pk=1)
        return settings

    @property
    def enabled_skills(self):
        return [
            skill for skill, enabled in (
                (ReviewCard.Skill.RECOGNITION, self.recognition_enabled),
                (ReviewCard.Skill.WRITING, self.writing_enabled),
                (ReviewCard.Skill.LISTENING, self.listening_enabled),
            ) if enabled
        ]
