"""Mots déclencheurs : normalisation du texte et recherche du son correspondant."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Generic, TypeVar

T = TypeVar("T")

MIN_LENGTH = 2
MAX_LENGTH = 40

EXACT = "exact"
CONTAINS = "contains"
MATCH_MODES = (EXACT, CONTAINS)


class TriggerError(ValueError):
    """Mot déclencheur refusé ; le message est affiché tel quel à l'utilisateur."""


def normalize(text: str) -> str:
    """Forme de comparaison : sans accents, sans casse, espaces réduits.

    « Pépite ! » et « pepite ! » déclenchent donc le même son.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def validate(trigger: str, mode: str) -> str:
    """Vérifie un mot déclencheur et rend sa forme de comparaison."""
    if mode not in MATCH_MODES:
        raise TriggerError("Mode de déclenchement inconnu.")
    key = normalize(trigger)
    if len(key) < MIN_LENGTH:
        raise TriggerError(f"Le mot déclencheur doit faire au moins {MIN_LENGTH} caractères.")
    if len(key) > MAX_LENGTH:
        raise TriggerError(f"Le mot déclencheur doit faire au plus {MAX_LENGTH} caractères.")
    if not any(c.isalnum() for c in key):
        raise TriggerError("Le mot déclencheur doit contenir au moins une lettre ou un chiffre.")
    return key


class TriggerIndex(Generic[T]):
    """Associe un message (déjà normalisé) à la valeur dont le mot déclencheur correspond.

    Tout mot déclenche quand le message entier lui est égal. En mode « contains », il
    déclenche aussi quand il apparaît comme mot entier au milieu d'une phrase.
    """

    def __init__(self, entries: Iterable[tuple[str, str, T]]) -> None:
        self._exact: dict[str, T] = {}
        self._contains: list[tuple[re.Pattern[str], T]] = []
        for key, mode, value in entries:
            self._exact[key] = value
            if mode == CONTAINS:
                pattern = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)")
                self._contains.append((pattern, value))

    def match(self, text_key: str) -> T | None:
        hit = self._exact.get(text_key)
        if hit is not None:
            return hit
        best: tuple[int, T] | None = None
        for pattern, value in self._contains:
            found = pattern.search(text_key)
            if found and (best is None or found.start() < best[0]):
                best = (found.start(), value)
        return best[1] if best else None
