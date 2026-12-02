"""Read lesson full texts as lines and sentences, and find known words in them.

Nothing here changes or stores the text: `Lesson.source_text` stays exactly as
published, and every page parses it again when it is shown. The texts are short,
so this is cheap and always reflects the current word list.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# Characters that end a sentence, and closing marks that stay with it.
TERMINAL = "。！？!?…"
CLOSERS = "”」』’）)"
# Variant spellings treated as the same character when matching (never when
# displaying). Du Chinese texts mix 裏 and 裡, for example.
VARIANTS = str.maketrans({"裏": "裡", "爲": "為"})

MARKER_RE = re.compile(r"^[~～※§].*[~～※§]$")  # song section labels such as ~前奏~
CHAPTER_RE = re.compile(r"^chapter\s+\d+$", re.IGNORECASE)
SPEAKER_RE = re.compile(r"^([^\s：:（(“「『]{1,12})[：:](.*)$")
PAREN_RE = re.compile(r"（[^）]*）|\([^)]*\)")
SENTENCE_RE = re.compile(rf".*?(?:[{TERMINAL}]+|\.{{3,}})[{CLOSERS}]*|.+$")
HAN_RE = re.compile(r"[㐀-鿿]")
HAN_RUN_RE = re.compile(r"[㐀-鿿]+")
# A leading [mm:ss], [mm:ss.s] or [h:mm:ss], optionally with an end time
# ([mm:ss.s-mm:ss.s]), as in imported video transcripts.
_CLOCK = r"(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)"
TIME_RE = re.compile(rf"^\[{_CLOCK}(?:-{_CLOCK})?\]\s*")


def _seconds(hours, minutes, secs):
    value = int(hours or 0) * 3600 + int(minutes) * 60 + float(secs)
    return int(value) if value == int(value) else value


def fold(text):
    return text.translate(VARIANTS)


_CONVERTERS = {}


def convert_script(text, to):
    """Convert between simplified and traditional (Taiwan) characters for display.

    Conversion is automatic (OpenCC) and can occasionally pick the wrong
    character, so pages label converted text and keep the published original.
    """
    config = {"traditional": "s2tw", "simplified": "t2s"}[to]
    if config not in _CONVERTERS:
        from opencc import OpenCC

        _CONVERTERS[config] = OpenCC(config)
    return _CONVERTERS[config].convert(text)


@dataclass
class Heading:
    kind = "heading"
    title: str
    subtitle: str = ""


@dataclass
class Break:
    kind = "break"


@dataclass
class Line:
    kind = "line"
    number: int
    text: str
    speaker: str = ""
    segments: list = field(default_factory=list)
    seconds: float | None = None  # where the line starts in the video, if timestamped
    end_seconds: float | None = None  # where the speech ends, when the text says
    time_url: str = ""

    @property
    def time(self):
        return "" if self.seconds is None else format_time(self.seconds)


def format_time(seconds, precise=False):
    """mm:ss (h:mm:ss from an hour on); `precise` adds tenths of a second (mm:ss.s)."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    text = f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60:02d}:{rest % 60:02d}"
    if precise:
        text += f".{min(9, round((seconds - whole) * 10))}"
    return text


def max_match(run, forms, longest):
    """Split a run of Chinese characters into words found in `forms` (folded).

    Runs forward and backward maximum matching and keeps the result with fewer
    words, then fewer single characters, then the backward one: 大國師 becomes
    大|國師, not 大國|師. Characters not in `forms` come back as single tokens.
    """
    folded = fold(run)

    def match(backward):
        tokens, end = [], len(run)
        index = end if backward else 0
        while (index > 0) if backward else (index < end):
            for size in range(min(longest, index if backward else end - index), 0, -1):
                start = index - size if backward else index
                if size == 1 or folded[start:start + size] in forms:
                    tokens.append(run[start:start + size])
                    index += -size if backward else size
                    break
        return tokens[::-1] if backward else tokens

    forward, backward = match(False), match(True)
    score = lambda tokens: (len(tokens), sum(1 for token in tokens if len(token) == 1))
    return forward if score(forward) < score(backward) else backward


def _ends_sentence(text):
    return text.rstrip(CLOSERS + " ").endswith(tuple(TERMINAL + ".：:；;")) or text.endswith(tuple(CLOSERS))


def parse_text(text, *, is_song=False):
    """Split a full text into headings, stanza breaks and numbered lines.

    Songs keep one line per lyric line. Other texts rejoin lines that were
    wrapped in the middle of a sentence (common in PDF copies). A leading
    "Name：" is read as a speaker only when most lines look like a script, so
    prose such as 他說：“…” is left alone. A leading [mm:ss] timestamp is kept
    as the line's start time, and a timestamped line always starts a new line.
    """
    raw_lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    nonblank = [TIME_RE.sub("", line) for line in raw_lines if line]
    speaker_lines = sum(1 for line in nonblank if SPEAKER_RE.match(line))
    is_script = not is_song and nonblank and speaker_lines / len(nonblank) >= 0.3

    blocks = []
    pending_subtitle = False
    for line in raw_lines:
        if not line:
            if blocks and not isinstance(blocks[-1], (Break, Heading)):
                blocks.append(Break())
            continue
        seconds = end_seconds = None
        time_match = TIME_RE.match(line)
        if time_match:
            parts = time_match.groups()
            seconds = _seconds(*parts[:3])
            end_seconds = _seconds(*parts[3:]) if parts[4] else None
            line = line[time_match.end():]
            if not line:
                continue
        if MARKER_RE.match(line):
            continue
        if CHAPTER_RE.match(line):
            blocks.append(Heading(line))
            pending_subtitle = True
            continue
        if pending_subtitle:
            pending_subtitle = False
            if isinstance(blocks[-1], Heading):
                blocks[-1].subtitle = line
                continue
        speaker_match = SPEAKER_RE.match(line) if is_script else None
        previous = blocks[-1] if blocks else None
        if (
            not is_song
            and seconds is None
            and isinstance(previous, Line)
            and not speaker_match
            and not _ends_sentence(previous.text)
        ):
            previous.text += line
            continue
        if speaker_match:
            blocks.append(Line(0, speaker_match.group(2).strip(), speaker=speaker_match.group(1),
                               seconds=seconds, end_seconds=end_seconds))
        else:
            blocks.append(Line(0, line, seconds=seconds, end_seconds=end_seconds))
    while blocks and isinstance(blocks[-1], Break):
        blocks.pop()
    number = 0
    for block in blocks:
        if isinstance(block, Line):
            number += 1
            block.number = number
    return blocks


PAIRS = {"“": "”", "「": "」", "『": "』", "（": "）", "(": ")"}


def _trim_unpaired(text):
    """Drop an opening or closing mark left behind when a quote spans sentences."""
    if text and text[0] in PAIRS and PAIRS[text[0]] not in text:
        text = text[1:]
    if text and text[-1] in PAIRS.values():
        opener = next(o for o, c in PAIRS.items() if c == text[-1])
        if opener not in text:
            text = text[:-1]
    return text.strip()


def split_sentences(text):
    return [_trim_unpaired(part.strip()) for part in SENTENCE_RE.findall(text) if HAN_RE.search(part)]


class Matcher:
    """Finds known words in text by longest match on any of their written forms.

    Each word is looked up by its traditional and simplified forms, and by each
    side of a "哪裡/哪兒" style entry. When one form belongs to several words
    (simplified 只 is both 只 and 隻), words from the lesson's own vocabulary win.
    In a traditional text, a word whose traditional form is exactly the text
    wins next. Otherwise all candidates are kept, best guess first, so pages can
    show that the match is ambiguous.
    """

    def __init__(self, words):
        self.forms = defaultdict(list)
        traditional_chars, simplified_chars = set(), set()
        for word in words:
            traditional_chars.update(word.traditional)
            simplified_chars.update(word.simplified)
            seen = set()
            for value in (word.traditional, word.simplified):
                for form in value.split("/"):
                    form = fold(form.strip())
                    if form and form not in seen:
                        seen.add(form)
                        self.forms[form].append(word)
        self.lengths = sorted({len(form) for form in self.forms}, reverse=True)
        # Characters known only from simplified forms (们, 妈) show a text is simplified.
        self.simplified_only = frozenset(simplified_chars - traditional_chars)
        self.traditional_only = frozenset(traditional_chars - simplified_chars)

    def is_simplified(self, text):
        simplified = sum(1 for char in text if char in self.simplified_only)
        traditional = sum(1 for char in text if char in self.traditional_only)
        return simplified > traditional

    def tokens(self, text, prefer=frozenset(), simplified=None):
        """Yield (start, end, candidate words) for each match, best candidate first."""
        if simplified is None:
            simplified = self.is_simplified(text)
        folded = fold(text)
        index, length = 0, len(text)
        while index < length:
            for size in self.lengths:
                if index + size > length:
                    continue
                candidates = self.forms.get(folded[index:index + size])
                if candidates:
                    yield index, index + size, self.rank(candidates, text[index:index + size], prefer, simplified)
                    index += size
                    break
            else:
                index += 1

    @staticmethod
    def rank(candidates, original, prefer, simplified):
        if len(candidates) == 1:
            return candidates
        preferred = [word for word in candidates if word.pk in prefer]
        if len(preferred) == 1:
            return preferred
        pool = preferred or candidates
        form = (lambda word: word.simplified) if simplified else (lambda word: word.traditional)
        exact = [word for word in pool if form(word) == original]
        if len(exact) == 1 and not simplified:
            return exact
        # Best guess first: a word written the same in both scripts (你 over 妳).
        best = sorted(exact or pool, key=lambda word: word.traditional != original)
        return best + [word for word in candidates if word not in best]

    def segments(self, text, prefer=frozenset(), simplified=None):
        """Split text into plain and matched pieces: [{"text", "words"}].

        "words" holds one word for a clear match, or several when ambiguous.
        """
        pieces, position = [], 0
        for start, end, words in self.tokens(text, prefer, simplified):
            if start > position:
                pieces.append({"text": text[position:start], "words": []})
            pieces.append({"text": text[start:end], "words": words})
            position = end
        if position < len(text):
            pieces.append({"text": text[position:], "words": []})
        return pieces

    def word_ids(self, text, prefer=frozenset(), simplified=None):
        """Ids of the words found; every candidate counts for an ambiguous match."""
        return [word.pk for _, _, words in self.tokens(text, prefer, simplified) for word in words]


def line_segments(text, matcher, prefer=frozenset(), simplified=None):
    """Matched pieces of one line, with (…) stage directions marked."""
    pieces, position = [], 0
    for match in PAREN_RE.finditer(text):
        if match.start() > position:
            pieces += matcher.segments(text[position:match.start()], prefer, simplified)
        pieces += [{**piece, "direction": True} for piece in matcher.segments(match.group(), prefer, simplified)]
        position = match.end()
    if position < len(text):
        pieces += matcher.segments(text[position:], prefer, simplified)
    return pieces


def lesson_prefer(lesson):
    return frozenset(word.pk for word in lesson.vocabulary.all())


def video_time_url(url, seconds):
    """A link to `seconds` into a YouTube video, or '' for other URLs."""
    if not re.match(r"https?://(www\.|m\.)?(youtube\.com/watch|youtu\.be/)", url or ""):
        return ""
    url = re.sub(r"([?&])t=\d+s?&?", r"\1", url).rstrip("?&")
    return f"{url}{'&' if '?' in url else '?'}t={max(0, int(seconds) - 1)}s"


def youtube_id(url):
    """The video id of a YouTube watch or youtu.be link, or ''."""
    match = re.match(r"https?://(?:(?:www\.|m\.)?youtube\.com/watch\?(?:.*&)?v=|youtu\.be/)([\w-]{11})", url or "")
    return match.group(1) if match else ""


def parse_lesson(lesson):
    return parse_text(lesson.source_text, is_song=lesson.source.kind == "song")


def lesson_blocks(lesson, matcher):
    """Parsed blocks of a lesson's full text, with matched segments on each line."""
    prefer = lesson_prefer(lesson)
    simplified = matcher.is_simplified(lesson.source_text)
    blocks = parse_lesson(lesson)
    for block in blocks:
        if isinstance(block, Line):
            block.segments = line_segments(block.text, matcher, prefer, simplified)
    return blocks


@dataclass
class TextSentence:
    lesson: object
    line: int
    text: str
    before: str
    after: str
    word_ids: frozenset


def corpus_sentences(lessons, matcher):
    """Every sentence of every full text, with the words found in it.

    The sentence before and after are kept for context. In songs a sentence is
    one lyric line.
    """
    sentences = []
    for lesson in lessons:
        if not lesson.source_text.strip():
            continue
        prefer = lesson_prefer(lesson)
        simplified = matcher.is_simplified(lesson.source_text)
        flat = []
        for block in parse_lesson(lesson):
            if not isinstance(block, Line):
                continue
            parts = [block.text] if lesson.source.kind == "song" else split_sentences(block.text)
            flat += [(block.number, part) for part in parts]
        for index, (number, text) in enumerate(flat):
            sentences.append(TextSentence(
                lesson=lesson,
                line=number,
                text=text,
                before=flat[index - 1][1] if index else "",
                after=flat[index + 1][1] if index + 1 < len(flat) else "",
                word_ids=frozenset(matcher.word_ids(text, prefer, simplified)),
            ))
    return sentences


def examples_for(word_id, sentences, limit=6, exclude_lesson=None):
    """Example sentences for a word, spread across lessons.

    Sentences near a comfortable reading length come first, so a bare "你！"
    does not crowd out a fuller line.
    """
    by_lesson = defaultdict(list)
    seen = set()
    for sentence in sentences:
        if word_id not in sentence.word_ids or sentence.lesson.pk == exclude_lesson:
            continue
        key = (sentence.lesson.pk, sentence.text)
        if key in seen:  # repeated chorus lines
            continue
        seen.add(key)
        by_lesson[sentence.lesson.pk].append(sentence)
    def fit(sentence):
        return abs(len(sentence.text) - 14)

    queues = [sorted(group, key=fit) for group in by_lesson.values()]
    queues.sort(key=lambda group: fit(group[0]))
    picked = []
    while queues and len(picked) < limit:
        for group in list(queues):
            picked.append(group.pop(0))
            if not group:
                queues.remove(group)
            if len(picked) == limit:
                break
    return picked


def sentence_counts(sentences):
    """How many distinct sentences each word appears in, across all texts."""
    counts = Counter()
    for sentence in sentences:
        counts.update(sentence.word_ids)
    return counts


def highlight(sentence, word, matcher):
    """Pieces of an example sentence with the given word marked."""
    prefer = lesson_prefer(sentence.lesson)
    simplified = matcher.is_simplified(sentence.lesson.source_text)
    return [
        {"text": piece["text"], "hit": any(w.pk == word.pk for w in piece["words"])}
        for piece in matcher.segments(sentence.text, prefer, simplified)
    ]
