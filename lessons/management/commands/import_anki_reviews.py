from datetime import UTC, datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from lessons import srs
from lessons.anki_sync import AnkiSyncError, anki_request, batches, sync_anki_progress
from lessons.models import AnkiProgress, Review, ReviewCard


class Command(BaseCommand):
    help = (
        "Copy every Anki review of your matched cards into this site's review history "
        "(as the words' recognition cards) and reschedule those cards from it. "
        "Safe to run again: earlier imported reviews are replaced. Anki is never changed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-sync", action="store_true",
            help="Use the last word-to-card matching instead of refreshing it from Anki first.",
        )

    def handle(self, *args, **options):
        try:
            if not options["no_sync"]:
                result = sync_anki_progress()
                self.stdout.write(f"Matched {result['matched']} words to Anki cards.")
            progress = {p.card_id: p for p in AnkiProgress.objects.all()}
            if not progress:
                raise CommandError("No words are matched to Anki cards. Refresh Anki progress first.")
            history = {}
            for group in batches(list(progress)):
                history.update(anki_request("getReviewsOfCards", cards=group))
        except AnkiSyncError as error:
            raise CommandError(str(error)) from error

        srs.ensure_cards()
        imported = rebuilt = 0
        with transaction.atomic():
            for card_id, item in progress.items():
                card = ReviewCard.objects.filter(word_id=item.word_id, skill=ReviewCard.Skill.RECOGNITION).first()
                if card is None:
                    continue  # the word is no longer in any lesson
                rows = history.get(str(card_id), history.get(card_id, []))
                card.reviews.filter(origin=Review.Origin.ANKI).delete()
                reviews = [
                    Review(
                        card=card,
                        rating=row["ease"],
                        reviewed_at=datetime.fromtimestamp(row["id"] / 1000, tz=UTC),
                        duration_ms=row.get("time") or None,
                        origin=Review.Origin.ANKI,
                    )
                    # ease 0 marks a manual reschedule, not an answer
                    for row in rows if row.get("ease") in (1, 2, 3, 4)
                ]
                Review.objects.bulk_create(reviews)
                imported += len(reviews)
                card.suspended = item.state == AnkiProgress.State.SUSPENDED or card.suspended
                srs.rebuild(card)
                rebuilt += 1
        self.stdout.write(self.style.SUCCESS(
            f"Imported {imported} Anki reviews and rescheduled {rebuilt} recognition cards."
        ))
