"""The preview reports related archived rows without exposing their content."""

from robothor.memory import withdrawal


class CountCursor:
    def __init__(self, count: int) -> None:
        self.count = count
        self.sql = ""
        self.params: tuple[object, ...] = ()

    def execute(self, sql: str, params: tuple[object, ...]) -> None:
        self.sql = sql
        self.params = params

    def fetchone(self) -> tuple[int]:
        return (self.count,)


def test_preview_counts_only_direct_unforgotten_archived_siblings_in_same_scope() -> None:
    cur = CountCursor(2)
    assert (
        withdrawal.archived_sibling_impact(
            cur, tenant_id="synthetic", fact_id=7, active_summaries=[11, 12]
        )
        == 2
    )
    assert "count(DISTINCT" in cur.sql
    assert "source_fact_ids" in cur.sql
    assert "scope_kind" in cur.sql and "scope_id" in cur.sql
    assert "forgotten" in cur.sql and "is_active" in cur.sql
    assert "fact_text" not in cur.sql
    assert cur.params[0] == "synthetic"
    assert set(cur.params[1]) == {7, 11, 12}
    assert set(cur.params[2]) == {7, 11, 12}
