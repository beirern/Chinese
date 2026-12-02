"""Data for the lesson video player: timed lines split into words with short meanings.

Built from the reader's parsed blocks, so saved words keep the reader's matching
and known/new classes. Other Chinese text is split with CC-CEDICT so every word
can show a meaning on hover. Nothing is stored; pages build this when shown.
"""

from .dictionary import dictionary, main_entry, short_definition
from .transcripts import HAN_RE, HAN_RUN_RE, Line, fold, format_time, max_match

LONGEST_WORD = 8
# A line stays up until its speech ends (plus a short hold so it can be read),
# never past the next line's start. Older transcripts have no end times, so
# estimate how long the line takes to say.
HOLD_SECONDS, MIN_SECONDS = 0.6, 1.0
ESTIMATE_MIN, BASE_SECONDS, SECONDS_PER_CHARACTER = 2.5, 1.2, 0.4


def player_data(blocks, state_of, translations=None):
    """{"lines": [{"n", "s", "e", "time", "en", "k": [token]}], "glossary": {key: entry}}.

    A token is {"x": text} plus, for words, "g" (a glossary key) and "c" (CSS
    classes). `state_of(word)` gives a saved word's (state, label).
    `translations` maps a line's start time as written (mm:ss.s) to English.
    """
    translations = translations or {}
    try:
        cedict = dictionary()
    except (OSError, EOFError):
        cedict = {}
    timed = [block for block in blocks if isinstance(block, Line) and block.seconds is not None]
    glossary, lines = {}, []
    for index, line in enumerate(timed):
        if line.end_seconds is not None:
            end = max(line.end_seconds + HOLD_SECONDS, line.seconds + MIN_SECONDS)
        else:
            characters = len(HAN_RE.findall(line.text))
            end = line.seconds + max(ESTIMATE_MIN, BASE_SECONDS + SECONDS_PER_CHARACTER * characters)
        if index + 1 < len(timed):
            end = min(end, timed[index + 1].seconds)
        tokens = []
        for piece in line.segments:
            word = piece.get("word")
            if word:
                key = f"w{word.pk}"
                if key not in glossary:
                    glossary[key] = {"t": word.traditional, "p": word.pinyin, "e": word.english,
                                     "s": state_of(word)[1], "id": word.pk}
                tokens.append({"x": piece["text"], "g": key, "c": piece.get("classes", "tw")})
            else:
                tokens.extend(_dictionary_tokens(piece["text"], cedict, glossary))
        lines.append({"n": line.number, "s": line.seconds, "e": round(end, 2), "time": line.time,
                      "en": translations.get(format_time(line.seconds, precise=True), ""), "k": tokens})
    return {"lines": lines, "glossary": glossary}


def _gloss(entries):
    """The main entry's meaning, plus other readings (such as a surname) after it."""
    entry = main_entry(entries)
    others = [e for e in entries if e is not entry][:2]
    meaning = short_definition(entry, 140)
    if others:
        meaning += "; also " + "; ".join(f"{e['pinyin']} {short_definition(e, 60)}" for e in others)
    return {"t": entry["traditional"], "p": entry["pinyin"], "e": meaning}


def _dictionary_tokens(text, cedict, glossary):
    tokens, position = [], 0
    for run in HAN_RUN_RE.finditer(text):
        if run.start() > position:
            tokens.append({"x": text[position:run.start()]})
        for word in max_match(run.group(), cedict, LONGEST_WORD):
            entries = cedict.get(fold(word))
            if not entries:
                tokens.append({"x": word})
                continue
            key = f"d{word}"
            if key not in glossary:
                glossary[key] = _gloss(entries)
            tokens.append({"x": word, "g": key, "c": "dw"})
        position = run.end()
    if position < len(text):
        tokens.append({"x": text[position:]})
    return tokens
