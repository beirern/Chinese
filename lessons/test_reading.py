from django.test import TestCase
from django.urls import reverse

from . import srs
from .models import Lesson, ReviewCard, Sentence, Source, Word
from .transcripts import (
    Break,
    Heading,
    Line,
    Matcher,
    corpus_sentences,
    examples_for,
    parse_text,
    split_sentences,
)


def lines(blocks):
    return [(block.speaker, block.text) for block in blocks if isinstance(block, Line)]


class ParseTextTests(TestCase):
    def test_script_rejoins_wrapped_lines_and_reads_speakers(self):
        text = "人物：克里、威利\n旁白：很久以前，\n有三隻小豬。\n（威利走到門\n邊。）\n克里：是誰啊？"
        self.assertEqual(lines(parse_text(text)), [
            ("人物", "克里、威利"),
            ("旁白", "很久以前，有三隻小豬。"),
            ("", "（威利走到門邊。）"),
            ("克里", "是誰啊？"),
        ])

    def test_prose_keeps_colons_and_semicolon_lines(self):
        text = "Chapter 1\n\n我是貓\n\n    他說：“你好！”\n    星期一，我在商店吃飯；\n    星期二，我在學校。\nChapter 2\n名字"
        blocks = parse_text(text)
        self.assertEqual(blocks[0], Heading("Chapter 1", "我是貓"))
        self.assertEqual(lines(blocks), [("", "他說：“你好！”"), ("", "星期一，我在商店吃飯；"), ("", "星期二，我在學校。")])
        self.assertEqual(blocks[-1], Heading("Chapter 2", "名字"))
        self.assertEqual([block.number for block in blocks if isinstance(block, Line)], [1, 2, 3])

    def test_song_keeps_lines_drops_markers_and_marks_stanzas(self):
        blocks = parse_text("~前奏~\n有一個 美麗的小女孩\n她的名字\n\n\n※§間奏§※\n小薇呀\n~尾奏~", is_song=True)
        self.assertEqual(lines(blocks), [("", "有一個 美麗的小女孩"), ("", "她的名字"), ("", "小薇呀")])
        self.assertIsInstance(blocks[2], Break)
        self.assertEqual(len(blocks), 4)

    def test_sentences_drop_unpaired_quotes(self):
        self.assertEqual(split_sentences("“你！我很好。”他說。English"), ["你！", "我很好。", "他說。"])


class MatcherTests(TestCase):
    def setUp(self):
        self.blow = Word.objects.create(traditional="吹", simplified="吹", pinyin="chuī", english="to blow")
        self.blow_down = Word.objects.create(traditional="吹倒", simplified="吹倒", pinyin="chuīdǎo", english="to blow down")
        self.bad = Word.objects.create(traditional="壞蛋", simplified="坏蛋", pinyin="huàidàn", english="bad guy")
        self.where = Word.objects.create(traditional="哪裡/哪兒", simplified="哪里/哪儿", pinyin="nǎlǐ", english="where")
        self.only = Word.objects.create(traditional="只", simplified="只", pinyin="zhǐ", english="only")
        self.measure = Word.objects.create(traditional="隻", simplified="只", pinyin="zhī", english="measure word")
        self.people = Word.objects.create(traditional="們", simplified="们", pinyin="men", english="plural")
        self.matcher = Matcher(Word.objects.all())

    def found(self, text, prefer=frozenset(), simplified=None):
        return [(text[s:e], [w.traditional for w in words]) for s, e, words in self.matcher.tokens(text, prefer, simplified)]

    def test_longest_match_and_simplified_forms(self):
        self.assertEqual(self.found("把房子吹倒，你这个坏蛋"), [("吹倒", ["吹倒"]), ("坏蛋", ["壞蛋"])])

    def test_each_side_of_a_slash_entry_and_variant_characters_match(self):
        self.assertEqual(self.found("在哪兒？在哪裏？"), [("哪兒", ["哪裡/哪兒"]), ("哪裏", ["哪裡/哪兒"])])

    def test_shared_simplified_form_prefers_lesson_vocabulary(self):
        self.assertEqual(self.found("三只", simplified=True), [("只", ["只", "隻"])])
        self.assertEqual(self.found("三只", prefer=frozenset({self.measure.pk}), simplified=True), [("只", ["隻"])])
        self.assertEqual(self.found("只有", simplified=False), [("只", ["只"])])

    def test_script_detection(self):
        self.assertTrue(self.matcher.is_simplified("他们"))
        self.assertFalse(self.matcher.is_simplified("他們"))

    def test_examples_spread_across_lessons_and_skip_repeated_lines(self):
        song = Source.objects.create(name="Song", kind=Source.Kind.SONG)
        story = Source.objects.create(name="Story", kind=Source.Kind.VIDEO)
        Lesson.objects.create(source=song, title="A", description="", source_text="風吹過\n風吹過\n吹啊吹")
        Lesson.objects.create(source=story, title="B", description="", source_text="威利：我要吹了！")
        sentences = corpus_sentences(Lesson.objects.select_related("source"), self.matcher)
        examples = examples_for(self.blow.pk, sentences)
        self.assertEqual(sorted(e.lesson.title for e in examples), ["A", "A", "B"])
        self.assertEqual(sum(e.text == "風吹過" for e in examples), 1)


class ReadingPageTests(TestCase):
    def setUp(self):
        self.source = Source.objects.create(name="Little Fox", kind=Source.Kind.VIDEO)
        self.blow = Word.objects.create(traditional="吹", simplified="吹", pinyin="chuī", english="to blow")
        self.tears = Word.objects.create(traditional="眼淚", simplified="眼泪", pinyin="yǎnlèi", english="tears")
        self.missing = Word.objects.create(traditional="生火", simplified="生火", pinyin="shēng huǒ", english="to light a fire")
        self.lesson = Lesson.objects.create(
            source=self.source, title="Pigs", description="Folktale",
            source_text="旁白：他擦着眼泪。\n威利：我要吹了！<b>\n旁白：吹倒了。",
        )
        self.lesson.vocabulary.add(self.blow, self.tears, self.missing)
        srs.ensure_cards()
        card = ReviewCard.objects.get(word=self.blow, skill=ReviewCard.Skill.RECOGNITION)
        for rating in (1, 1, 1, 3):
            srs.review(card, rating)
        song_source = Source.objects.create(name="成都", creator="趙雷", kind=Source.Kind.SONG)
        self.song = Lesson.objects.create(source=song_source, title="成都", description="Song", source_text="讓我掉下眼淚的\n不止昨夜的酒")
        Sentence.objects.create(lesson=self.song, text="讓我掉下眼淚的").words.add(self.tears)

    def test_reader_highlights_words_and_escapes_text(self):
        response = self.client.get(reverse("lesson-detail", args=[self.lesson.pk]))
        self.assertContains(response, f'data-word="{self.tears.pk}"')
        self.assertContains(response, 'class="tw lw known"')
        self.assertContains(response, "&lt;b&gt;")
        self.assertNotContains(response, "<b>\n")
        self.assertContains(response, 'id="line-3"')
        self.assertEqual(response.context["missing_from_text"], [self.missing])
        panel = response.context["panel_words"][self.tears.pk]
        self.assertEqual(panel["examples"][0]["url"], reverse("lesson-detail", args=[self.song.pk]) + "#line-1")

    def test_vocabulary_and_saved_tabs(self):
        response = self.client.get(reverse("lesson-detail", args=[self.lesson.pk]) + "?tab=vocabulary")
        self.assertContains(response, "to light a fire")
        response = self.client.get(reverse("lesson-detail", args=[self.song.pk]) + "?tab=saved")
        self.assertContains(response, "讓我掉下眼淚的")

    def test_word_page_lists_examples_with_links_to_the_line(self):
        response = self.client.get(reverse("word-detail", args=[self.tears.pk]))
        self.assertContains(response, reverse("lesson-detail", args=[self.lesson.pk]) + "#line-1")
        self.assertContains(response, '<span class="hit">眼泪</span>', html=True)
        self.assertContains(response, "saved by hand")

    def test_word_list_search_and_filters(self):
        url = reverse("word-list")
        self.assertEqual([r["word"] for r in self.client.get(url, {"q": "chui"}).context["rows"]], [self.blow])
        self.assertEqual([r["word"] for r in self.client.get(url, {"q": "tears"}).context["rows"]], [self.tears])
        self.assertEqual([r["word"] for r in self.client.get(url, {"state": "missing"}).context["rows"]], [self.blow])
        in_text = {r["word"] for r in self.client.get(url, {"state": "in-text"}).context["rows"]}
        self.assertEqual(in_text, {self.blow, self.tears})

    def test_search_finds_words_lessons_and_lines(self):
        response = self.client.get(reverse("search"), {"q": "吹"})
        self.assertIn(self.blow, response.context["words"])
        self.assertEqual({line["sentence"].text for line in response.context["lines"]}, {"我要吹了！", "吹倒了。"})
        self.assertIn(self.lesson, self.client.get(reverse("search"), {"q": "pigs"}).context["lessons"])

    def test_library_groups_songs_and_filters(self):
        response = self.client.get(reverse("lesson-list"))
        shelves = response.context["shelves"]
        self.assertTrue(shelves[-1]["songs"])
        self.assertEqual(shelves[-1]["lessons"], [self.song])
        self.assertEqual(shelves[-1]["key"], "songs")
        self.assertContains(response, '<details class="shelf" data-key="songs">')  # collapsible per source
        for shelf in shelves:
            words = sum(lesson.word_count for lesson in shelf["lessons"])
            known = sum(lesson.known_count for lesson in shelf["lessons"])
            self.assertEqual(shelf["known_percent"], round(known / words * 100) if words else None)
        response = self.client.get(reverse("lesson-list"), {"kind": "video", "transcript": "1"})
        self.assertEqual([s["source"] for s in response.context["shelves"]], [self.source])

    def test_home_shows_latest_transcript_and_missed_words(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.context["latest_text"], self.song)
        self.assertContains(response, "Again ×3")
        self.assertContains(response, 'aria-current="page"')
