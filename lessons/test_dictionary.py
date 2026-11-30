from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .dictionary import dictionary, pinyin_marks
from .models import Lesson, ReviewCard, Source, Word


class DictionaryDataTests(SimpleTestCase):
    def test_bundled_dictionary_has_english_and_taiwan_reading(self):
        entries = dictionary()
        self.assertTrue(any("lunch" in meaning for entry in entries["便當"] for meaning in entry["definitions"]))
        self.assertEqual(entries["便當"], entries["便当"])
        self.assertTrue(any(entry["taiwan_reading"] and entry["pinyin"] == "zhòng kàn" for entry in entries["中看"]))

    def test_pinyin_marks(self):
        self.assertEqual(pinyin_marks("nu:3 peng2 you5"), "nǚ péng you")
        self.assertEqual(pinyin_marks("liu2 shui3 ou3"), "liú shuǐ ǒu")


class LookupTests(TestCase):
    def setUp(self):
        self.url = reverse("word-lookup")
        self.word = Word.objects.create(traditional="便當", simplified="便当", pinyin="biàndāng", english="my saved lunchbox")

    def lookup(self, text, **kwargs):
        response = self.client.get(self.url, {"text": text, **kwargs})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_saved_definition_and_card_states_win_without_creating_cards(self):
        ReviewCard.objects.create(word=self.word, skill="recognition", suspended=True)
        counts = Word.objects.count(), ReviewCard.objects.count()
        data = self.lookup("便當", exact=1)
        entry = data["entries"][0]
        self.assertEqual(entry["definitions"], ["my saved lunchbox"])
        self.assertEqual(entry["skills"], [{"label": "Recognition", "state": "Suspended"}])
        self.assertEqual((Word.objects.count(), ReviewCard.objects.count()), counts)

    def test_longer_unknown_word_beats_saved_character(self):
        Word.objects.create(traditional="電", simplified="电", pinyin="diàn", english="electricity")
        data = self.lookup("我用電腦。", offset=2)
        self.assertEqual(data["text"], "電腦")
        self.assertEqual(data["entries"][0]["source"], "CC-CEDICT")

    def test_simplified_saved_match(self):
        self.assertEqual(self.lookup("便当", exact=1)["entries"][0]["id"], self.word.pk)

    def test_explicit_selection_does_not_fall_back_to_a_smaller_word(self):
        self.assertEqual(self.lookup("便當便當便當", exact=1)["entries"], [])

    def test_whitespace_does_not_shift_click_offset(self):
        data = self.lookup("  我用電腦。", offset=4)
        self.assertEqual((data["text"], data["start"], data["end"]), ("電腦", 4, 6))

    def test_multiple_saved_readings_prefer_lesson_but_keep_alternatives(self):
        other = Word.objects.create(traditional="便當", simplified="便当", pinyin="test", english="other reading")
        source = Source.objects.create(name="Test")
        lesson = Lesson.objects.create(source=source, title="Test", description="Test")
        lesson.vocabulary.add(other)
        entries = self.lookup("便當", exact=1, lesson=lesson.pk)["entries"]
        self.assertEqual([entry["id"] for entry in entries], [other.pk, self.word.pk])

    def test_saved_alias_and_variant_folding(self):
        word = Word.objects.create(traditional="哪裡/哪兒", simplified="哪里/哪儿", pinyin="nǎlǐ", english="where")
        self.assertEqual(self.lookup("哪裏", exact=1)["entries"][0]["id"], word.pk)

    def test_missing_dictionary_preserves_saved_lookup(self):
        with patch("lessons.dictionary.dictionary", side_effect=OSError):
            self.assertEqual(self.lookup("便當", exact=1)["entries"][0]["id"], self.word.pk)
            self.assertFalse(self.lookup("電腦", exact=1)["available"])

    def test_invalid_requests(self):
        for params in ({}, {"text": "字" * 241}, {"text": "字", "offset": "x"}, {"text": "字", "offset": 2}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_shared_lookup_loaded_outside_transcripts(self):
        response = self.client.get(reverse("journal-list"))
        self.assertContains(response, "lessons/lookup.js")
        self.assertContains(response, 'id="lookup-panel"')
