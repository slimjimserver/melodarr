"""Bounded alternate spellings for artist-scoped anime theme searches."""

import re
import unicodedata
from functools import lru_cache

import jaconv
from pykakasi import kakasi
from pykakasi.kanji import Kanwa

_romanizer = kakasi()
_kanwa = Kanwa()
_COMPOUND = re.compile(r"[\u3400-\u9fff]{2,4}")
_LOANWORD_ENDINGS = {
    "ight": "aito",
    "all": "o-ru",
    "ic": "ikku",
    "ow": "ou",
    "ay": "ei",
    "ar": "a-",
}


@lru_cache(maxsize=1024)
def _readings(character):
    # Kakasi normally selects the first, longest reading. Use the same
    # dictionary, excluding entries that require a particular context.
    entries = (_kanwa.load(character) or {}).get(character, ())
    return {
        "".join(item["hepburn"] for item in _romanizer.convert(kana))
        for kana, context in entries if kana and context is None
    }


def _reads_as(compound, target):
    # Track only positions reachable in the supplied spelling. Never
    # enumerate the Cartesian product of possible kanji readings.
    offsets = {0}
    for character in compound:
        offsets = {
            start + len(reading)
            for start in offsets for reading in _readings(character)
            if target.startswith(reading, start)
        }
        if not offsets:
            return False
    return len(target) in offsets


def matches_alternate_reading(title, targets):
    """Allow one compound to be read character by character within an exact title."""
    title = unicodedata.normalize("NFKC", str(title or ""))
    if not _COMPOUND.search(title) or len(title) > 160:
        return False
    tokens = _romanizer.convert(title)
    parts = ["".join(c for c in token["hepburn"].casefold() if c.isalnum()) for token in tokens]
    for index, token in enumerate(tokens):
        compound = token["orig"]
        if not _COMPOUND.fullmatch(compound):
            continue
        before, after = "".join(parts[:index]), "".join(parts[index + 1:])
        # Require a substantial unchanged part of the title. A short title
        # consisting solely of a homophone cannot establish a match.
        if len(before) + len(after) < 4:
            continue
        for target in targets:
            if target.startswith(before) and target.endswith(after):
                middle = target[len(before):len(target) - len(after)]
                if middle and _reads_as(compound, middle):
                    return True
    return False


def _loanword_reading(word):
    # Only try recognizable English spelling patterns. These are search
    # hints, never authoritative aliases or evidence for auto-confirmation.
    for ending, reading in _LOANWORD_ENDINGS.items():
        if word.endswith(ending):
            stem = word.removesuffix(ending).replace("ai", "ei")
            word = stem + reading
            break
    else:
        return ""
    word = re.sub(r"ar(?=[^aeiou])", "a-", word).replace("gi", "ji")
    word = re.sub("ll?", "r", word)
    word = re.sub(r"([sr])(?=[bcdfgjkmnptvz])", r"\1u", word)
    word = re.sub(r"([bgkf])(?=r)", r"\1u", word)
    return word


def katakana_hints(titles):
    """Suggest whole katakana titles only when no native spelling was supplied."""
    if len(titles) != 1 or not re.fullmatch(r"[A-Za-z]{4,32}(?: [A-Za-z]{3,32}){0,3}", titles[0]):
        return ()
    words = [_loanword_reading(word) for word in titles[0].lower().split()]
    if not all(words):
        return ()
    # Final English -ow can be spelled with ウ or a length mark.
    variants = ("".join(words), "".join(re.sub(r"ou$", "o-", word) for word in words))
    kana = dict.fromkeys(jaconv.alphabet2kata(value) for value in variants)
    return tuple(value for value in kana if re.fullmatch(r"[ァ-ヶー]+", value) and not value.startswith("ッ"))
