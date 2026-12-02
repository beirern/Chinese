from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .dictionary import dictionary
from .models import Lesson, Source, Word
from .player import _gloss

TEXT = "[00:10.5] 大王回宮了！\n[00:12] 陳塘關總兵是李靖將軍。\n[01:00] 好。\n[01:10.2-01:11.5] 來人！\n[01:12-01:12.2] 啊"


class WatchTabTests(TestCase):
    def setUp(self):
        source = Source.objects.create(name="哪吒傳奇", kind=Source.Kind.VIDEO)
        self.lesson = Lesson.objects.create(
            source=source, title="第一集", description="d", source_text=TEXT,
            source_text_url="https://www.youtube.com/watch?v=rta9Y16GM2U",
        )
        self.king = Word.objects.create(traditional="大王", simplified="大王", pinyin="dàwáng", english="king")
        self.lesson.vocabulary.add(self.king)

    def player(self):
        response = self.client.get(reverse("lesson-detail", args=[self.lesson.pk]), {"tab": "watch"})
        self.assertEqual(response.status_code, 200)
        return response, response.context["player"]

    def test_lines_have_start_and_end_times(self):
        _, data = self.player()
        starts_ends = [(line["s"], line["e"]) for line in data["lines"]]
        self.assertEqual(starts_ends[0], (10.5, 12))          # cut off by the next line
        self.assertEqual(starts_ends[1][0], 12)
        self.assertAlmostEqual(starts_ends[1][1], 12 + 1.2 + 0.4 * 10)  # estimated speaking time, then hidden
        self.assertEqual(starts_ends[2], (60, 62.5))           # short lines stay up at least 2.5 s
        self.assertEqual(starts_ends[3], (70.2, 72))           # speech end + 0.6 s hold, cut off by the next line
        self.assertEqual(starts_ends[4], (72, 73))             # at least 1 s on screen

    def test_saved_words_and_dictionary_words_have_meanings(self):
        _, data = self.player()
        tokens = data["lines"][0]["k"]
        king = next(token for token in tokens if token["x"] == "大王")
        self.assertEqual(data["glossary"][king["g"]]["e"], "king")
        self.assertIn("tw", king["c"])
        self.assertEqual("".join(token["x"] for token in tokens), "大王回宮了！")
        general = next(token for token in data["lines"][1]["k"] if token["x"] == "將軍")
        self.assertEqual(general["c"], "dw")
        self.assertIn("general", data["glossary"][general["g"]]["e"])
        self.assertIn("李靖", [token["x"] for token in data["lines"][1]["k"]])

    def test_other_readings_follow_the_main_meaning(self):
        gloss = _gloss(dictionary()["李"])
        self.assertEqual(gloss["p"], "lǐ")
        self.assertIn("plum", gloss["e"])
        self.assertIn("surname Li", gloss["e"])

    def test_line_translations(self):
        response, data = self.player()
        self.assertNotContains(response, 'id="english"')   # no translations yet: no English setting
        self.lesson.translations = {"00:10.5": "The king is back!", "01:10.2": "Guards!"}
        self.lesson.save()
        response, data = self.player()
        self.assertContains(response, 'id="english"')
        self.assertEqual([line["en"] for line in data["lines"]], ["The king is back!", "", "", "Guards!", ""])

    def test_translate_command_saves_english_by_start_time(self):
        with mock.patch("lessons.management.commands.translate_lesson.codex_translate",
                        return_value={"00:10.5": "The king is back!"}) as translate:
            call_command("translate_lesson", str(self.lesson.pk), stdout=StringIO())
        lines = translate.call_args.args[0]
        self.assertEqual(lines[0], {"t": 10.5, "text": "大王回宮了！"})
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.translations, {"00:10.5": "The king is back!"})

    def test_tab_and_time_links_need_a_youtube_link_and_timestamps(self):
        response, _ = self.player()
        self.assertContains(response, 'data-video="rta9Y16GM2U"')
        reader = self.client.get(reverse("lesson-detail", args=[self.lesson.pk]))
        self.assertContains(reader, 'href="?tab=watch"')
        self.assertContains(reader, 'href="?tab=watch&amp;t=10.5"')

        # A script may open with an untimed line (a cast list) and still be watchable.
        self.lesson.source_text = "人物：大王、李靖\n" + TEXT
        self.lesson.save()
        self.assertContains(self.client.get(reverse("lesson-detail", args=[self.lesson.pk])), 'href="?tab=watch"')

        self.lesson.source_text_url = "https://example.com/text"
        self.lesson.save()
        reader = self.client.get(reverse("lesson-detail", args=[self.lesson.pk]), {"tab": "watch"})
        self.assertNotContains(reader, 'href="?tab=watch"')
        self.assertIsNone(reader.context["player"])
