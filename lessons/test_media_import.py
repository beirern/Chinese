import json
import stat
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from . import media_import, srs
from .dictionary import main_entry
from .models import Lesson, ReviewCard, Source, Word
from .transcripts import Line, parse_text, video_time_url, youtube_id


class TimestampedTextTests(TestCase):
    def test_timestamps_become_line_times_and_never_merge(self):
        text = "[02:06] 大王回宮了\n[02:15] 很久很久以前\n[1:02:03] 商朝的紂王出兵"
        blocks = [block for block in parse_text(text) if isinstance(block, Line)]
        self.assertEqual([(b.text, b.seconds, b.speaker) for b in blocks], [
            ("大王回宮了", 126, ""), ("很久很久以前", 135, ""), ("商朝的紂王出兵", 3723, ""),
        ])
        self.assertEqual(blocks[2].time, "1:02:03")

    def test_tenths_of_a_second_and_end_times(self):
        blocks = [block for block in parse_text("[02:06.4] 大王回宮了\n[02:08.1-02:10] 好") if isinstance(block, Line)]
        self.assertAlmostEqual(blocks[0].seconds, 126.4)
        self.assertIsNone(blocks[0].end_seconds)
        self.assertEqual(blocks[0].time, "02:06")
        self.assertEqual((blocks[1].text, blocks[1].end_seconds), ("好", 130))

    def test_youtube_id(self):
        self.assertEqual(youtube_id("https://www.youtube.com/watch?v=rta9Y16GM2U&t=5s"), "rta9Y16GM2U")
        self.assertEqual(youtube_id("https://youtu.be/rta9Y16GM2U"), "rta9Y16GM2U")
        self.assertEqual(youtube_id("https://example.com/watch?v=rta9Y16GM2U"), "")

    def test_untimed_text_is_unchanged(self):
        blocks = [block for block in parse_text("很久以前，\n有三隻小豬。") if isinstance(block, Line)]
        self.assertEqual([(b.text, b.seconds) for b in blocks], [("很久以前，有三隻小豬。", None)])

    def test_video_time_url(self):
        self.assertEqual(video_time_url("https://www.youtube.com/watch?v=abc&t=502s", 126), "https://www.youtube.com/watch?v=abc&t=125s")
        self.assertEqual(video_time_url("https://youtu.be/abc", 10), "https://youtu.be/abc?t=9s")
        self.assertEqual(video_time_url("https://example.com/text", 10), "")


class CleanupTests(TestCase):
    def test_clean_segments_drops_noise_and_converts(self):
        segments = [
            {"start": 1, "text": "作詞・作曲 李宗盛"},
            {"start": 2, "text": "URL URL URL URL", "compression_ratio": 9},
            {"start": 3, "text": "Wonder how did you start now"},
            {"start": 4.6, "end": 6.25, "text": "这大汉什么时候是个头啊啊啊啊啊啊"},
            {"start": 5, "text": "喔"},
            {"start": 6, "text": "喔"},
        ]
        self.assertEqual(media_import.clean_segments(segments), [
            {"t": 4.6, "end": 6.2, "text": "這大漢什麼時候是個頭啊啊啊"},
            {"t": 5.0, "end": 5.0, "text": "喔"},
        ])

    def test_clean_segments_keeps_start_times_distinct(self):
        # Translations are keyed by start time, so two lines must never share one.
        segments = [
            {"start": 724.6, "end": 724.6, "text": "我说什么样"},
            {"start": 724.6, "end": 725.5, "text": "挺好听的"},
            {"start": 724.64, "end": 725.5, "text": "好"},
        ]
        self.assertEqual([(line["t"], line["end"]) for line in media_import.clean_segments(segments)],
                         [(724.6, 724.6), (724.7, 725.5), (724.8, 725.5)])

    def test_apply_cleanup(self):
        lines = [{"t": 1, "text": "陳堂關總兵禮敬"}, {"t": 2, "text": "中文字幕"}, {"t": 3, "text": "大王"}]
        result = {"lines": [{"line": 1, "text": "陳塘關總兵李靖。"}], "drop": [2], "uncertain": [3]}
        self.assertEqual(media_import.apply_cleanup(lines, result), [
            {"t": 1, "text": "陳塘關總兵李靖。", "uncertain": False},
            {"t": 3, "text": "大王", "uncertain": True},
        ])

    def test_source_text(self):
        self.assertEqual(media_import.source_text([{"t": 65.43, "end": 66.9, "text": "你好。"}]), "[01:05.4-01:06.9] 你好。")
        self.assertEqual(media_import.source_text([{"t": 65, "text": "你好。"}]), "[01:05.0] 你好。")

    REPLY = {"title": "第一集", "description": "A story.", "names": [], "lines": [], "drop": [], "uncertain": []}

    def fake_binary(self, directory, body):
        fake = Path(directory) / "agent"
        fake.write_text("#!/bin/sh\n" + body)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        return str(fake)

    def test_codex_cleanup_runs_exec_with_schema_and_reads_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            # A fake `codex` that saves the prompt and arguments, then writes the reply to the -o file.
            fake = self.fake_binary(directory, (
                f"cat > '{directory}/prompt.txt'\n"
                f"echo \"$@\" > '{directory}/args.txt'\n"
                "while [ $# -gt 0 ]; do [ \"$1\" = -o ] && out=\"$2\"; shift; done\n"
                f"echo '{json.dumps(self.REPLY)}' > \"$out\"\n"
            ))
            with mock.patch.object(media_import.shutil, "which", return_value=fake), override_settings(IMPORT_DIR=directory):
                result = media_import.codex_cleanup([{"t": 5, "text": "大王"}], "Nezha 01", "哪吒")
            self.assertEqual(result["title"], "第一集")
            prompt = (Path(directory) / "prompt.txt").read_text()
            self.assertIn("1|00:05|大王", prompt)
            self.assertIn("哪吒", prompt)
            args = (Path(directory) / "args.txt").read_text()
            for expected in ("exec -m gpt-6.1-terra", "model_reasoning_effort=medium", "--sandbox read-only", "--output-schema"):
                self.assertIn(expected, args)

    def test_translations_are_keyed_by_start_time(self):
        reply = {"lines": [{"line": 1, "english": "The king is back! "}, {"line": 2, "english": "  "}]}
        with mock.patch.object(media_import, "run_codex", return_value=reply) as run:
            english = media_import.codex_translate(
                [{"t": 21.0, "text": "大王回宮了！"}, {"t": 27.84, "text": "威武！"}], "第一集", "Nezha is born.")
        self.assertEqual(english, {"00:21.0": "The king is back!"})
        prompt = run.call_args.args[0]
        self.assertIn("1|大王回宮了！", prompt)
        self.assertIn("Nezha is born.", prompt)

    def test_missing_codex_is_reported(self):
        with mock.patch.object(media_import.shutil, "which", return_value=None):
            with self.assertRaises(media_import.MediaImportError):
                media_import.codex_cleanup([{"t": 0, "text": "你好"}], "")


class WordCandidateTests(TestCase):
    def test_known_words_are_left_out_and_saved_words_keep_their_values(self):
        source = Source.objects.create(name="Book")
        lesson = Lesson.objects.create(source=source, title="L1", description="d")
        known = Word.objects.create(traditional="大王", simplified="大王", pinyin="dàwáng", english="king")
        saved = Word.objects.create(traditional="孩子", simplified="孩子", pinyin="háizi", english="my child (saved)")
        lesson.vocabulary.add(known, saved)
        srs.ensure_cards()
        ReviewCard.objects.filter(word=known, skill=ReviewCard.Skill.RECOGNITION).update(state=ReviewCard.State.REVIEW)

        lines = [{"t": 0, "text": "大王，我的孩子呢？"}, {"t": 9, "text": "哪吒，孩子！"}]
        candidates = {c["traditional"]: c for c in media_import.word_candidates(lines, names=["哪吒"])}
        self.assertNotIn("大王", candidates)
        self.assertEqual(candidates["孩子"]["count"], 2)
        self.assertEqual(candidates["孩子"]["english"], "my child (saved)")
        self.assertTrue(candidates["孩子"]["saved"])
        self.assertTrue(candidates["哪吒"]["name"])
        self.assertFalse(candidates["孩子"]["name"])
        self.assertEqual(candidates["我"]["t"], 0)
        self.assertTrue(candidates["我"]["pinyin"])

    def test_only_single_characters_are_capped(self):
        lines = [{"t": 0, "text": "我你他。"}, {"t": 1, "text": "孩子"}]
        with mock.patch.object(media_import, "MAX_SINGLE_CHARACTERS", 2):
            words = [c["traditional"] for c in media_import.word_candidates(lines)]
        self.assertEqual(sorted(words), sorted(["孩子"] + [w for w in words if len(w) == 1]))
        self.assertEqual(sum(len(w) == 1 for w in words), 2)


class SegmentTests(TestCase):
    def test_backward_matching_fixes_greedy_splits(self):
        forms = {"大國", "國師", "大", "國", "師", "大王", "回宮", "了"}
        self.assertEqual(media_import.segment("大國師，大王回宮了！", forms, 2), ["大", "國師", "大王", "回宮", "了"])

    def test_ordinary_entry_is_preferred_over_surname(self):
        entries = [{"pinyin": "Shī", "definitions": ["surname Shi"]}, {"pinyin": "shī", "definitions": ["teacher"]}]
        self.assertEqual(main_entry(entries)["pinyin"], "shī")


class DefaultSelectionTests(TestCase):
    def test_all_multi_character_words_and_top_single_characters_without_names(self):
        words = (
            [{"traditional": "哪吒", "name": True}, {"traditional": "大王", "name": False}]
            + [{"traditional": chr(0x4E00 + i), "name": False} for i in range(25)]
            + [{"traditional": "妖孽", "name": False}]
        )
        selected = media_import.default_selection(words)
        self.assertNotIn(0, selected)
        self.assertIn(1, selected)
        self.assertIn(len(words) - 1, selected)
        self.assertEqual(sum(1 for i in selected if len(words[i]["traditional"]) == 1), 20)
        self.assertEqual(selected[-2], 21)  # the 20th single character; the 21st and later are left out


class ImportViewTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        override = override_settings(IMPORT_DIR=self.directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.source = Source.objects.create(name="哪吒傳奇", kind=Source.Kind.VIDEO)

    def finished_job(self):
        job = media_import.create_job(source_id=self.source.pk, url="https://www.youtube.com/watch?v=abc")
        media_import.update_job(
            job, status="done", title="第一集 哪吒出世", video_title="Nezha 01", description="Nezha is born.",
            cleaned=True, lines=[{"t": 126, "text": "大王回宮了。", "uncertain": False}, {"t": 130, "text": "孩子呢？", "uncertain": True}],
            translations={"02:06.0": "The king has returned."},
            words=[
                {"traditional": "大王", "simplified": "大王", "pinyin": "dàwáng", "english": "king", "count": 4, "t": 126, "line": "大王回宮了。", "name": False, "saved": False},
                {"traditional": "孩子", "simplified": "孩子", "pinyin": "háizi", "english": "child", "count": 2, "t": 130, "line": "孩子呢？", "name": False, "saved": False},
            ],
        )
        return job

    def test_form_requires_exactly_one_input(self):
        response = self.client.post(reverse("lesson-import"), {"source": self.source.pk})
        self.assertContains(response, "Give either a YouTube link or an audio file.")

    @mock.patch.object(media_import, "is_running", return_value=True)
    def test_progress_page_and_json(self, _running):
        job = media_import.create_job(source_id=self.source.pk, url="https://www.youtube.com/watch?v=abc")
        url = reverse("lesson-import-status", args=[job["id"]])
        self.assertContains(self.client.get(url), "Downloading audio")
        self.assertEqual(self.client.get(url, {"format": "json"}).json()["status"], "queued")
        self.assertEqual(self.client.get(reverse("lesson-import-status", args=["not-a-job"])).status_code, 404)

    def test_job_without_a_thread_shows_as_interrupted(self):
        job = media_import.create_job(source_id=self.source.pk, url="https://www.youtube.com/watch?v=abc")
        media_import.update_job(job, status="transcribing")
        response = self.client.get(reverse("lesson-import-status", args=[job["id"]]))
        self.assertContains(response, "interrupted because the server stopped")
        self.assertEqual(media_import.load_job(job["id"])["status"], "failed")

    def test_pick_words_then_prefill_lesson_form_and_save(self):
        job = self.finished_job()
        url = reverse("lesson-import-status", args=[job["id"]])
        page = self.client.get(url)
        self.assertContains(page, "Pick words to study")
        self.assertContains(page, "https://www.youtube.com/watch?v=abc&amp;t=125s")
        self.assertContains(page, "tline uncertain")

        response = self.client.post(url, {"word": ["1"]})
        self.assertRedirects(response, f"{reverse('lesson-create')}?import={job['id']}")
        form = self.client.get(response["Location"])
        self.assertContains(form, "Prefilled from")
        self.assertContains(form, "第一集 哪吒出世")
        self.assertContains(form, "[02:06.0] 大王回宮了。")
        self.assertEqual(form.context["entry_formset"].initial, [
            {"traditional": "孩子", "simplified": "孩子", "pinyin": "háizi", "english": "child"},
        ])

        lesson_form = form.context["lesson_form"]
        data = {name: lesson_form[name].value() or "" for name in lesson_form.fields}
        data.update({
            "words-TOTAL_FORMS": "1", "words-INITIAL_FORMS": "0",
            "words-0-traditional": "孩子", "words-0-simplified": "孩子", "words-0-pinyin": "háizi", "words-0-english": "child",
            "import": job["id"],
        })
        saved = self.client.post(reverse("lesson-create"), data)
        self.assertContains(form, f'name="import" value="{job["id"]}"')
        lesson = Lesson.objects.get(title="第一集 哪吒出世")
        self.assertRedirects(saved, reverse("lesson-detail", args=[lesson.pk]))
        self.assertEqual(lesson.translations, {"02:06.0": "The king has returned."})
        reader = self.client.get(reverse("lesson-detail", args=[lesson.pk]))
        self.assertContains(reader, 'class="time" href="https://www.youtube.com/watch?v=abc&amp;t=125s"')
