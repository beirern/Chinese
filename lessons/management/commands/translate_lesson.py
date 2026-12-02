"""Add English line translations to a lesson with a timestamped full text."""

from django.core.management.base import BaseCommand, CommandError

from lessons.media_import import MediaImportError, codex_translate
from lessons.models import Lesson
from lessons.transcripts import Line, parse_lesson


class Command(BaseCommand):
    help = "Translate each timestamped line of a lesson into English with headless Codex (replaces existing translations)."

    def add_arguments(self, parser):
        parser.add_argument("lesson_ids", nargs="+", type=int)

    def handle(self, *args, **options):
        for lesson_id in options["lesson_ids"]:
            try:
                lesson = Lesson.objects.select_related("source").get(pk=lesson_id)
            except Lesson.DoesNotExist:
                raise CommandError(f"No lesson {lesson_id}.")
            lines = [
                {"t": block.seconds, "text": block.text}
                for block in parse_lesson(lesson) if isinstance(block, Line) and block.seconds is not None
            ]
            if not lines:
                raise CommandError(f"“{lesson.title}” has no timestamped lines to translate.")
            self.stdout.write(f"Translating {len(lines)} lines of “{lesson.title}”…")
            try:
                lesson.translations = codex_translate(lines, lesson.title, lesson.description)
            except MediaImportError as error:
                raise CommandError(str(error))
            lesson.save(update_fields=["translations"])
            self.stdout.write(self.style.SUCCESS(f"Saved {len(lesson.translations)} of {len(lines)} line translations."))
