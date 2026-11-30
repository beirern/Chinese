from django.test import TestCase
from django.urls import reverse

from .models import Lesson, Source, Word


class LessonSourceTextTests(TestCase):
    def test_create_edit_and_clear_original_text_without_changing_vocabulary(self):
        source = Source.objects.create(name="Little Fox Chinese", kind=Source.Kind.VIDEO)
        word = Word.objects.create(
            traditional="豬", simplified="猪", pinyin="zhū", english="pig",
        )
        text = "旁白：有三只小猪。\n（他们走了一会儿。）"
        data = {
            "source": source.pk,
            "title": "Three Little Pigs",
            "description": "A folktale",
            "source_text": text,
            "source_text_url": "https://example.com/story",
            "words-TOTAL_FORMS": "1",
            "words-INITIAL_FORMS": "0",
            "words-0-traditional": word.traditional,
            "words-0-simplified": word.simplified,
            "words-0-pinyin": word.pinyin,
            "words-0-english": word.english,
        }
        response = self.client.post(reverse("lesson-create"), data)
        lesson = Lesson.objects.get()
        self.assertRedirects(response, reverse("lesson-detail", args=[lesson.pk]))
        self.assertEqual(lesson.source_text, text)
        self.assertEqual(lesson.source_text_url, data["source_text_url"])
        edit_url = reverse("lesson-edit", args=[lesson.pk])
        self.assertEqual(self.client.get(edit_url).context["lesson_form"].initial["source_text"], text)

        data["source_text"] = "第一行。\n第二行。"
        self.assertRedirects(self.client.post(edit_url, data), reverse("lesson-detail", args=[lesson.pk]))
        lesson.refresh_from_db()
        self.assertEqual(lesson.source_text, data["source_text"])
        data.update(source_text="", source_text_url="")
        self.assertRedirects(self.client.post(edit_url, data), reverse("lesson-detail", args=[lesson.pk]))
        lesson.refresh_from_db()
        self.assertEqual((lesson.source_text, lesson.source_text_url), ("", ""))
        self.assertEqual(list(lesson.vocabulary.all()), [word])
        self.assertEqual(Word.objects.count(), 1)

    def test_full_text_is_escaped_and_invalid_source_url_is_rejected(self):
        source = Source.objects.create(name="Source")
        lesson = Lesson.objects.create(
            source=source, title="Reading", description="Context",
            source_text='<script>alert("text")</script>\n原文',
            source_text_url="https://example.com/original",
        )
        response = self.client.get(reverse("lesson-detail", args=[lesson.pk]))
        self.assertContains(response, "<summary>Full text</summary>", html=True)
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, '<script>alert("text")</script>')
        self.assertContains(response, 'href="https://example.com/original"')
        response = self.client.post(reverse("lesson-edit", args=[lesson.pk]), {
            "source": source.pk, "title": lesson.title, "description": lesson.description,
            "source_text": "Original text", "source_text_url": "javascript:alert(1)",
            "words-TOTAL_FORMS": "0", "words-INITIAL_FORMS": "0",
        })
        self.assertIn("source_text_url", response.context["lesson_form"].errors)
        lesson.refresh_from_db()
        self.assertEqual(lesson.source_text_url, "https://example.com/original")
