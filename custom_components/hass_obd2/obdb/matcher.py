"""Match an NHTSA vehicle (make, model, series) to OBDb repository names."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import difflib
import re

MAKE_ALIASES = {
    "vw": "volkswagen",
    "chevy": "chevrolet",
    "mercedes": "mercedesbenz",
    "alfa": "alfaromeo",
}
FUZZY_CUTOFF = 0.75
MAX_CANDIDATES = 15


def normalize(text: str) -> str:
    """Lowercase and drop everything except letters and digits."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def normalize_make(make: str) -> str:
    """Normalize a make and apply the alias table."""
    key = normalize(make)
    return MAKE_ALIASES.get(key, key)


@dataclass(frozen=True, slots=True)
class RepoCandidate:
    """A possible repository for a vehicle."""

    name: str
    score: float
    reason: str


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Matching outcome: an optional proposal and ranked alternatives."""

    proposal: RepoCandidate | None
    candidates: tuple[RepoCandidate, ...]

    @property
    def ambiguous(self) -> bool:
        """Return True if no single repository could be proposed."""
        return self.proposal is None


def match_repos(
    repos: Iterable[str],
    make: str,
    model: str,
    series: str | None = None,
) -> MatchResult:
    """Rank repositories for a vehicle.

    Only an exact make+model key or a single clear longest-prefix match becomes the
    proposal. Fuzzy hits are suggestions, never proposals.
    """
    make_key = normalize_make(make)
    model_key = normalize(model)
    series_key = normalize(series) if series else ""
    scored: dict[str, RepoCandidate] = {}

    def offer(name: str, score: float, reason: str) -> None:
        if name not in scored or scored[name].score < score:
            scored[name] = RepoCandidate(name, round(score, 3), reason)

    for repo in repos:
        repo_key = normalize(repo)
        if not repo_key.startswith(make_key):
            continue
        repo_model = repo_key[len(make_key) :]
        if not repo_model:
            continue
        if repo_model == model_key:
            offer(repo, 100, "exact")
        elif series_key and repo_model == series_key:
            offer(repo, 90, "series")
        elif model_key.startswith(repo_model):
            offer(repo, 70 + 20 * len(repo_model) / len(model_key), "prefix")
        elif repo_model.startswith(model_key) and model_key:
            offer(repo, 50 + 10 * len(model_key) / len(repo_model), "partial")
        else:
            ratio = difflib.SequenceMatcher(None, model_key, repo_model).ratio()
            if ratio >= FUZZY_CUTOFF:
                offer(repo, 30 * ratio, "similar")

    ranked = sorted(scored.values(), key=lambda c: (-c.score, c.name))[:MAX_CANDIDATES]
    return MatchResult(_pick_proposal(ranked), tuple(ranked))


def _pick_proposal(ranked: list[RepoCandidate]) -> RepoCandidate | None:
    if not ranked:
        return None
    best = ranked[0]
    if best.reason == "exact":
        return best
    if best.reason in {"series", "prefix"}:
        ties = [c for c in ranked if c.score == best.score]
        return best if len(ties) == 1 else None
    return None


def search_repos(repos: Iterable[str], query: str, limit: int = 30) -> list[str]:
    """Return repositories whose normalized name contains every query word."""
    words = [normalize(w) for w in re.split(r"[\s-]+", query) if normalize(w)]
    if not words:
        return []
    hits = [r for r in repos if all(w in normalize(r) for w in words)]
    return sorted(hits, key=lambda r: (len(r), r))[:limit]
