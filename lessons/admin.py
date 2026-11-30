from django.contrib import admin
from .models import JournalEntry, Lesson, Review, ReviewCard, Sentence, Source, Word
from .forms import JournalEntryForm


@admin.register(JournalEntry)
class JournalEntryAdmin(admin.ModelAdmin):
    form = JournalEntryForm
    list_display = ("written_on", "title", "text", "help_used_labels", "created_at", "updated_at")
    search_fields = ("title", "text", "english_note")
    date_hierarchy = "written_on"
    readonly_fields = ("created_at", "updated_at")


@admin.register(Word)
class WordAdmin(admin.ModelAdmin):
    list_display = ("traditional", "simplified", "pinyin", "english")
    search_fields = ("traditional", "simplified", "pinyin", "english")


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ("title", "source")
    list_filter = ("source",)
    search_fields = ("title", "description", "source_text")
    filter_horizontal = ("vocabulary",)


@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    list_display = ("name", "creator", "kind", "url")
    list_filter = ("kind",)
    search_fields = ("name", "creator")


@admin.register(Sentence)
class SentenceAdmin(admin.ModelAdmin):
    list_display = ("text", "lesson")
    list_filter = ("lesson",)
    search_fields = ("text",)
    filter_horizontal = ("words",)


class ReviewInline(admin.TabularInline):
    model = Review
    extra = 0
    readonly_fields = ("rating", "reviewed_at", "duration_ms", "origin", "note")
    can_delete = False


@admin.register(ReviewCard)
class ReviewCardAdmin(admin.ModelAdmin):
    """Schedules come from the review history, so only suspension is edited here."""

    list_display = ("word", "skill", "state", "due", "suspended")
    list_filter = ("skill", "state", "suspended")
    search_fields = ("word__traditional", "word__pinyin", "word__english")
    readonly_fields = ("word", "skill", "state", "step", "stability", "difficulty", "due", "last_review", "created_at")
    inlines = (ReviewInline,)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("card", "rating", "reviewed_at", "origin", "note")
    list_filter = ("origin", "rating", "card__skill")
    date_hierarchy = "reviewed_at"
    readonly_fields = ("card", "rating", "reviewed_at", "duration_ms", "origin", "note")
