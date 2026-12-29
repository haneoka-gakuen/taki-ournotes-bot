"""Display and comparison policy for ranking scores. Source validation is independent."""

DEFAULT_SONG_SCORE_LIMIT = 50_000_000


def exceeds_score_limit(score: int | None, limit: int | None) -> bool:
    return limit is not None and score is not None and score > limit
