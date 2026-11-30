# Chinese Study Site

## Language preference

Always respond to the user in English. The user writes Chinese in traditional characters; when they do, include a brief comment on grammar and style. If suggesting a more natural or accurate Chinese phrasing, write it in traditional characters. If their Chinese already reads well, say so briefly.

## Purpose and current scope

This is a personal, context-first Chinese study site focused on Taiwanese usage and traditional characters. Vocabulary is collected from lessons and their source material (textbooks, songs, videos, graded readers) rather than as a disconnected word list. Lessons are entered through a web form, optionally with the full published text, which the site turns into a reader with the learner's words highlighted. The site has its own spaced-repetition review (recognition, writing and listening), replacing Anki as the place where studying happens; Anki is kept only as a source of past review history and a CSV export. `/chat/` is a work-in-progress conversation partner and is deliberately not integrated with the rest of the site. Photo OCR, YouTube lesson creation, and speaking practice are future ideas.

## Layout of the code

- `chinese_site/` holds settings and the root URL configuration. `settings.py` loads the git-ignored `.env` without overriding real environment variables; never commit or print API keys.
- `lessons/` is the only app:
  - `models.py`: data model (below).
  - `reading_views.py`: Today, Library, lesson reader, Words, word page, search.
  - `review_views.py`: the review session, undo, suspending a card, and review settings.
  - `views.py`: lesson/source forms, practice, progress, journal, chat, Anki refresh and CSV export.
  - `srs.py`: scheduling (FSRS), the daily queue, undo and rebuilding schedules.
  - `transcripts.py`: parsing full texts into lines and sentences, word matching, examples, character conversion.
  - `anki_sync.py`, `anki_fields.py`: read-only AnkiConnect access and the CSV/card field layout.
  - `chat.py`, `speech.py`: the chat backend and local Whisper transcription.
  - `context_processors.py`: marks the current sidebar entry and supplies the review count badge.
  - `management/commands/`: `import_anki_reviews` and `build_progress_report` (writes a static public report to `docs/`).
  - `static/lessons/`: `site.css` (the whole look), `reader.js`, `review.js`, `practice.js`/`practice.css`, chat scripts, and vendored Hanzi Writer 3.7.3.
- Tests: `tests.py`, `test_source_text.py`, `test_reading.py`, `test_srs.py`.
- `db.sqlite3` is the local database. Preserve it and existing records when changing the schema.

## Pages

- Every page extends `base.html`: a dark sidebar (Today, Review with a due-count badge, Library, Words, Practice, Journal, Progress, Chat, Add lesson, Admin) and a search box that ⌘K/Ctrl+K focuses. Styling lives in `site.css`; Inter is used for interface text and Noto Serif TC for Chinese (both from Google Fonts). Colors: paper `#f6f4ef`, ink `#1b1f23`, jade accent `#1e6b5c`, vermilion `#b23e1e`.
- `/` Today: the review card (cards due by skill, Start review, Writing only), the latest transcript with a sample line, words most often answered Again, recent lessons, a journal prompt, and, until any review exists, instructions for importing Anki history.
- `/review/` (focus mode, no sidebar): one card at a time; Space reveals, 1–4 grades, Z undoes. `?skill=writing` (or `recognition`, `listening`, repeatable) limits the session. When nothing is left it shows the day's summary. Answers POST to `/review/<card_id>/`; `/review/undo/` removes the last answer given on the site. `/review/settings/` holds the review settings.
  - Recognition shows the characters, then pinyin, meaning, simplified form and an example line from a transcript.
  - Writing shows the English. "On screen" runs a Hanzi Writer quiz per character and suggests a grade (0 mistakes Good, 1–2 Hard, 3+ or a stroke hint Again; the note records the mistakes). "On paper" is self-graded. The answer replays the stroke order. Hanzi Writer's stroke order can differ from Taiwan conventions.
  - Listening plays the word with the browser's zh-TW voice, then reveals it.
- `/lessons/` Library: lessons grouped by source, all songs on one shelf, filters by kind and "Has transcript", and the share of each lesson's words whose recognition card has started.
- `/lessons/<id>/` reader (saving the lesson form redirects here), with tabs:
  - Transcript: numbered lines with speakers and headings, highlighting by recognition state (this lesson's words, all words, or off), optional pinyin, and a 繁/简 toggle. A side panel (`reader.js`) shows a clicked word's meaning, skill states, occurrences in the text, lines from other texts, related words, and "Could also be" for ambiguous matches. Lesson words that never appear are listed under "Not found in this text". The raw text is in a "Full text" section.
  - Vocabulary and Saved lines (the lesson's `Sentence` records).
- `/words/` table: search by characters, pinyin (tones optional) or English; filters New, Learning, Reviewing, Keep missing (2+ Again answers), Suspended, In a transcript; R·W·L dots per skill; next review; transcript line counts. Source/lesson scoping, the Anki snapshot refresh and the Anki CSV export sit in a collapsed section.
- `/words/<id>/` word page: example lines from all transcripts (with the line before and after and a link to the line in the reader), saved Sentences, each skill's card with Suspend/Resume, recent answers, the last Anki snapshot, lessons, and other words sharing each character. Edit opens the word in Django admin.
- `/search/`: words, lessons, and (for Chinese queries) transcript lines.
- `/practice/`: free listening and paper-writing practice over chosen sources or lessons. It never changes a schedule.
- `/progress/`: answers per day for 14 days, share of answers that weren't Again, card states per skill, vocabulary growth, and the Anki snapshot chart.
- `/journal/`: dated Chinese writing entries.
- `/lessons/new/`, `/lessons/<id>/edit/`, `/sources/new/`: forms. `/admin/` is Django admin; review cards are read-only there apart from suspension.
- `/chat/` (work in progress, keep separate): streams replies from OpenRouter (`OPENROUTER_API_KEY` or `OPENROUTER_KEY`, default model `deepseek/deepseek-v4.1-flash`) or a local Ollama (`OLLAMA_URL`); `CHAT_PROVIDER` and `CHAT_MODEL` override. The system prompt is rebuilt per request from Anki-studied words, other words, recent lessons, sentences and journal entries. Voice mode records with an AudioWorklet, detects utterance ends by volume, and posts 16 kHz PCM to `/chat/transcribe/`, transcribed locally by mlx-whisper (`WHISPER_MODEL`, macOS only) with Chinese forced and hallucinations filtered. Replies are spoken sentence by sentence, skipping corrections and glosses. `/chat/warm/` preloads Whisper and, for Ollama, the model; warm-up and chat must use the same `MODEL_OPTIONS`. History lives in sessionStorage only.

## Spaced repetition

- Scheduling uses FSRS via the `fsrs` package with its default model parameters (not yet tuned to the user's history) and no fuzzing.
- Settings live in the single `ReviewSettings` row (`ReviewSettings.current()`), edited at `/review/settings/` (linked from Review, the review summary and Today): new cards per day (default 10), maximum reviews per day (0 = no limit; learning steps are never capped; the most overdue come first), desired retention (0.70–0.97, default 0.90), learning steps (default `1m 10m`) and relearning steps (default `10m`) written like `1m 10m 1h 1d`, maximum interval in days, and which skills are on. `srs.scheduler()` builds an FSRS scheduler from them. Saving with "Reschedule" checked and a spacing setting changed calls `srs.rebuild_all()`, which replays every studied card's history under the new settings; otherwise changes apply from each card's next answer.
- Every lesson word has one `ReviewCard` per skill (recognition, writing, listening). `srs.ensure_cards()` creates missing cards; review pages and Today call it.
- `Review` rows are the source of truth. A card's state, stability, difficulty and due date are the result of replaying its reviews; `srs.rebuild(card)` recomputes them, and undo and the Anki import rely on that. Do not edit schedule fields by hand.
- The queue (`srs.queue`): learning steps once due, then reviews due by the end of the local day (`TIME_ZONE` is America/Los_Angeles) up to the daily review limit, then new cards up to the new-card limit, which come from the most recently added lessons first, interleaved by skill. Disabled skills are skipped. A word's writing and listening cards start only after its recognition card has. Only one skill per word is shown each day. When nothing else is left, a learning step due within 20 minutes is shown early. The result also reports how many reviews the daily limit held back.
- "Known" across the site (highlighting, Library percentages, Words status) means the recognition card is learning, reviewing or relearning and not suspended.
- `uv run python manage.py import_anki_reviews` (Anki desktop open with AnkiConnect) refreshes the word-to-card matching, copies each matched card's Anki answers into its word's recognition card as `origin="anki"` reviews, carries over Anki suspension, and rebuilds the schedule. Re-running replaces earlier imported reviews; `--no-sync` reuses the last matching. Anki is never written to.
- Anki remains readable only: `AnkiProgress` is a snapshot refreshed from the Words page and shown on word and progress pages; the CSV export still works. Chat still reads `AnkiProgress`.

## Transcripts

- `Lesson.source_text` is stored exactly as published and never rewritten; everything below happens at display time, and nothing derived from it is stored. Pages recompute it, which is fast at the current size (tens of short texts).
- Parsing (`parse_text`): blank lines become breaks. Songs keep one line per lyric line and hide section markers such as `~前奏~` and `※§間奏§※`. Other texts rejoin lines wrapped mid-sentence, read `Chapter N` plus the next line as a heading, and treat a leading `Name：` as a speaker only when at least 30% of lines look like that (so prose like `他說：“…”` is left alone). Text in （…） is styled as a stage direction. Sentences for examples split after 。！？… and drop unpaired quote marks.
- Matching (`Matcher`): longest match on each word's traditional and simplified forms and on each side of entries like `哪裡/哪兒`, with 裏/裡 and 爲/為 folded. A text counts as simplified when it has more simplified-only than traditional-only characters (judged from the word list). When a form belongs to several words (simplified 只 is 只 and 隻; 你 is 你 and 妳), the lesson's own vocabulary wins; in a traditional text an exact traditional form wins; otherwise all candidates are kept, best guess first.
- Examples (`examples_for`) spread across lessons, skip repeated lines, and prefer sentences around 14 characters long.
- The reader's 繁/简 toggle converts with OpenCC (`opencc-python-reimplemented`): `s2tw` (simplified to Taiwan-standard traditional characters, no vocabulary substitution) and `t2s`. Traditional is the default view, and converted text is labelled as automatic. Example lines on word pages and in review are shown as published.

## Data model and invariants

- `Word`: one vocabulary unit (a character, a word such as 東西, or an expression such as 感興趣). Keep the automatic numeric primary key. Traditional, simplified, pinyin and English are required; traditional is the primary display form. `(traditional, pinyin)` is unique, so one traditional form can have several readings. Pinyin uses tone marks and word-based spacing (shénme shíhòu, not shén me shí hòu). A few entries hold two forms separated by `/` (哪裡/哪兒, 臺灣/台灣); matching treats each side as a form, and writing and speech use the first.
- `Source`: the book, textbook, video, song or other material (`kind`), with optional creator and URL.
- `Lesson`: belongs to a source; has a title, a context description, optional `source_text` and `source_text_url` (labelled "Full text" and "Full text source URL"), and `vocabulary`, a plain many-to-many to `Word`. Titles are unique per source. There are no textbook sections or row positions; the former `LessonWord` model was removed in migration 0006.
- `Sentence`: a line saved by hand for one lesson, linked to the words in it. Words in sentences or transcripts are not lesson vocabulary.
- `JournalEntry`: dated writing with an optional English note and which help tools were used.
- `AnkiProgress`: one-to-one with `Word`, the last snapshot of its Anki card (state, interval, answer counts).
- `ReviewSettings`: the single row of review settings described above.
- `ReviewCard`: one per `(word, skill)`, with FSRS fields (`state` new/learning/review/relearning, `step`, `stability`, `difficulty`, `due`, `last_review`) and `suspended`.
- `Review`: one answer (`rating` 1–4, `reviewed_at`, `duration_ms`, `origin` site/anki, `note`).
- The lesson form saves the lesson and its words atomically. It reuses a word with matching traditional characters and pinyin only when simplified and English also match; conflicts are shown to the user, never silently overwritten. A new reading of existing characters must be confirmed.

## Setup and common commands

Python 3.13+. Dependencies are in `pyproject.toml` (Django, fsrs, opencc-python-reimplemented, and mlx-whisper on macOS) with `uv.lock`. From the project root:

```sh
uv sync
uv run python manage.py migrate
uv run python manage.py check
uv run python manage.py test
uv run python manage.py runserver
uv run python manage.py import_anki_reviews   # once, with Anki open
```

Create schema changes with `makemigrations` and apply them with `migrate`; commit migration files with model changes. Never reset or replace the SQLite database to apply schema changes. Don't run the dev server on port 8765: AnkiConnect uses it.

## Implementation guidance

### Shared English word lookup

`dictionary.py` serves read-only `/lookup/` requests. Saved `Word` definitions and skill states take priority for the matched word; otherwise it uses the bundled, unmodified CC-CEDICT release in `lessons/data/cedict.txt.gz` (attribution and update instructions in `lessons/data/README.txt`). Explicit Taiwan pronunciation notes override the dictionary's default reading; other readings are not Taiwan-verified. It does not create vocabulary or review cards. `lookup.js`/`lookup.css`, loaded by the shared base template, support clicking Chinese reading text and exact selection with a button or Alt+L, including dynamic content. Links and editable controls retain their normal behavior. Longest matching words containing the clicked character win; selection overrides the guess. Saved words on transcript pages retain the richer reader panel. No external service is called during lookup, and no schema migration is needed.

Keep the schema and dependencies small. Do not store derived transcript data unless it becomes slow or something must be attached to individual lines. Keep review history append-only apart from undo and re-imports. Do not introduce a separate phrase model or treat sentence or transcript words as lesson vocabulary. Treat future OCR or video ingestion as a prefill path for lesson data the user reviews before saving. Keep chat separate from the rest of the site until the user says otherwise.
