"""Shared scoring rules for maintenance and human corrections."""

from __future__ import annotations

_MARKER = "importance_scored_at"
DEFAULT = 0.5
EARNED_SQL = "(0.05 * COALESCE(reinforcement_count, 0))"
_BASE_SQL = f"LEAST({DEFAULT} + {EARNED_SQL}, 1.0)"

# Repeated observations add 0.05 to the default before the first assessment.
# Only that baseline is eligible. Purposeful scores and older assessments
# may lack a marker. Allow for the rounding of repeated float additions.
UNSCORED_SQL = (
    f"NOT (COALESCE(metadata, '{{}}'::jsonb) ? '{_MARKER}') "
    f"AND ABS(importance_score - {_BASE_SQL}) < 1e-6"
)
STAMP_SQL = f"COALESCE(metadata, '{{}}'::jsonb) || jsonb_build_object('{_MARKER}', NOW())"


def edit_assignments(*, text_changed: bool) -> str:
    """Keep metadata and priority changes in the same edit statement.

    Bind the keys to remove and the metadata to merge. Preserve open pairs
    for the sweep, but record which links predate the new wording so recall
    cannot redirect an old search. Reset only an active, marked assessment.
    Keep reinforcement and unmarked deliberate priorities.
    """
    merged = "(COALESCE(metadata, '{}'::jsonb) - %s::text[]) || %s::jsonb"
    if not text_changed:
        return f"metadata = {merged}"
    return f"""
        metadata = (({merged}) || CASE
            WHEN jsonb_typeof(metadata->'conflict_open') = 'array'
                 AND metadata->'conflict_open' <> '[]'::jsonb
            THEN jsonb_build_object('conflict_edited', metadata->'conflict_open')
            ELSE '{{}}'::jsonb END)
                   - CASE WHEN is_active THEN ARRAY['{_MARKER}'] ELSE ARRAY[]::text[] END,
        importance_score = CASE
            WHEN is_active AND metadata ? '{_MARKER}' THEN {_BASE_SQL}
            ELSE importance_score
        END
    """
