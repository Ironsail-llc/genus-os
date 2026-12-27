"""Extended memory benchmark adapters, registry, and experiment matrices.

These local approximations support development experiments. They do not
implement official leaderboard protocols. Callers supply authorized data.

Extends :mod:`robothor.memory.eval_bench_data` with:
- Benchmark metadata registry (``BENCHMARK_REGISTRY``, ``list_benchmarks``).
- Pure loaders, reader prompts, and scoring adapters for:
  - ``longmemeval_v2`` (expertise accumulation across sessions)
  - ``ama_bench`` (long agent trajectory memory)
  - ``nolima`` (non-lexical recall without keyword overlap)
- Experiment A (``A0``–``A4``) extraction matrix constants and Experiment C's
  10-variant retrieval matrix across 5 recall token budgets (recording actual
  tokenizer counts alongside the production 4,000-char cap).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from robothor.memory.eval_bench_data import (
        Benchmark,
        BenchQuestion,
        PromptItem,
    )

# --------------------------------------------------------------------------- #
# Benchmark registry
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BenchmarkMeta:
    name: str
    scoring_mode: str
    description: str


BENCHMARK_REGISTRY: dict[str, BenchmarkMeta] = {
    "longmemeval": BenchmarkMeta(
        name="longmemeval",
        scoring_mode="judge_accuracy",
        description="Long-term conversational memory across multi-session chat histories.",
    ),
    "longmemeval_v2": BenchmarkMeta(
        name="longmemeval_v2",
        scoring_mode="judge_accuracy",
        description="Multi-session expertise and procedure accumulation across sessions.",
    ),
    "ama_bench": BenchmarkMeta(
        name="ama_bench",
        scoring_mode="trajectory_f1",
        description="Long-horizon agent trajectory memory (actions, observations, causal traces).",
    ),
    "nolima": BenchmarkMeta(
        name="nolima",
        scoring_mode="non_lexical_recall",
        description="Long-context needle recall with minimal or zero lexical overlap.",
    ),
    "locomo": BenchmarkMeta(
        name="locomo",
        scoring_mode="token_f1",
        description="Multi-session conversational memory suite scored by token F1.",
    ),
}


def list_benchmarks() -> tuple[str, ...]:
    """List all registered memory benchmarks."""
    return tuple(BENCHMARK_REGISTRY.keys())


# --------------------------------------------------------------------------- #
# Date & token utilities
# --------------------------------------------------------------------------- #

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "did",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "he",
        "her",
        "his",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "she",
        "someone",
        "that",
        "the",
        "their",
        "there",
        "they",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)
_WORD_RE = re.compile(r"[a-z0-9]+")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_any_timestamp(value: str | None, fallback: datetime) -> datetime:
    if value is None or not value.strip():
        return fallback
    cleaned = value.strip()
    try:
        from robothor.memory.eval_bench_data import parse_longmemeval_date

        return parse_longmemeval_date(cleaned)
    except ValueError:
        pass
    iso = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    try:
        dt = datetime.fromisoformat(iso)
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise ValueError(f"unreadable date or timestamp {value!r}")


def _looks_like_abstention(text: str) -> bool:
    # Decline to reward a hedge followed by a guess, or a word in a claim.
    value = " ".join(text.casefold().split()).rstrip(".!")
    return (
        re.fullmatch(
            r"(?:(?:it|this|the(?: (?!is |was |and |or |but |not |never )[a-z_][\w-]*){1,6}) (?:is|was) )?"
            r"(?:not (?:mentioned|discussed|provided)|unknown|unanswerable|no information)"
            r"(?: in the (?:trajectory|context(?: passages)?|history))?"
            r"|(?:i )?(?:cannot determine|can't determine|cannot tell|don't know|do not know)"
            r"|not in the (?:trajectory|context)",
            value,
        )
        is not None
    )


def _answer_tokens(text: str) -> list[str]:
    """Retain distinctions such as -5 vs 5, 1.2 vs 12, and A-1 vs A1."""
    normalized = re.sub(r"\b(\w+)n['’]t\b", r"\1 not", text.casefold())
    return re.findall(r"[+-]?\w+(?:[./:-]\w+)*|[^\s\w]", normalized.strip().rstrip(".!"))


def _answer_match(prediction: str, gold: str, *, partial: bool = False) -> float:
    pred, ref = _answer_tokens(prediction), _answer_tokens(gold)
    if not ref or not pred:
        return 0.0
    if pred == ref:
        return 1.0
    # Short answers need an unambiguous response. Accept a simple lead-in.
    for prefix in (["the", "answer", "is"], ["it", "is"], ["answer", ":"]):
        if pred == prefix + ref:
            return 1.0
    # Check the lead-in separately. A hedge or competing clause must not
    # gain credit even if a later phrase repeats the expected value.
    suffix = pred[-len(ref) :] == ref
    lead = pred[: -len(ref)] if suffix else pred
    ambiguous = {
        "not",
        "never",
        "no",
        "or",
        "but",
        "instead",
        "maybe",
        "possibly",
        "perhaps",
        "likely",
        "probably",
        "might",
        "may",
        "could",
        "guess",
        "unsure",
        "cannot",
        "either",
        "nor",
        "and",
        "rather",
        "?",
        ";",
        "/",
    }
    if any(word in ambiguous and (suffix or word not in ref) for word in lead):
        return 0.0
    if len(ref) == 1:
        # Only an explicit, single-value declaration can introduce a lone
        # token. In particular a number buried in a sentence is insufficient.
        return float(
            suffix
            and re.fullmatch(
                r"the(?: (?!is |was |and |from |to )[a-z_][\w-]*){1,6} "
                r"(?:is|was)(?: set to)?",
                " ".join(lead),
            )
            is not None
        )
    for i, token in enumerate(lead):
        # A comma can introduce a causal explanation or competing answers.
        if token == "," and (suffix or token not in ref) and lead[i + 1 : i + 2] != ["because"]:
            return 0.0
    if suffix:
        return 1.0
    if not partial:
        return 0.0
    shared = sum((Counter(pred) & Counter(ref)).values())
    return 2 * shared / (len(pred) + len(ref))


# --------------------------------------------------------------------------- #
# LongMemEval-V2 (expertise accumulation across sessions)
# --------------------------------------------------------------------------- #


def load_longmemeval_v2(path: str | Path) -> Benchmark:
    """Load a LongMemEval-V2 JSON dataset (parallel arrays or structured sessions)."""
    from robothor.memory.eval_bench_data import (
        TURN_SPACING_SECONDS,
        BenchHistory,
        Benchmark,
        BenchQuestion,
        BenchSession,
        BenchTurn,
    )

    file = Path(path)
    data = json.loads(file.read_text(encoding="utf-8"))
    histories: dict[str, BenchHistory] = {}
    questions: list[BenchQuestion] = []
    base_clock = datetime(2026, 1, 1, tzinfo=UTC)

    for idx, entry in enumerate(data):
        qid = str(entry.get("question_id") or entry.get("id") or f"v2-{idx}")
        if qid in histories:
            raise ValueError(f"duplicate history ID {qid!r}")
        raw_sessions: list[tuple[str, datetime, list[dict[str, Any]]]] = []
        if "sessions" in entry and isinstance(entry["sessions"], list):
            for s_idx, sess in enumerate(entry["sessions"]):
                sid = str(sess.get("session_id") or sess.get("id") or f"s-{s_idx}")
                at = _parse_any_timestamp(
                    str(sess.get("date") or sess.get("timestamp") or ""),
                    base_clock + timedelta(days=s_idx),
                )
                turns = list(sess.get("turns") or sess.get("messages") or [])
                raw_sessions.append((sid, at, turns))
        else:
            for s_idx, (sid, date_s, turns) in enumerate(
                zip(
                    entry.get("haystack_session_ids") or (),
                    entry.get("haystack_dates") or (),
                    entry.get("haystack_sessions") or (),
                    strict=True,
                )
            ):
                at = _parse_any_timestamp(str(date_s), base_clock + timedelta(days=s_idx))
                raw_sessions.append((str(sid), at, list(turns)))

        if len({sid for sid, _, _ in raw_sessions}) != len(raw_sessions):
            raise ValueError(f"duplicate session ID in history {qid!r}")
        raw_sessions.sort(key=lambda item: item[1])
        sessions: list[BenchSession] = []
        answer_turns: list[str] = []
        for sid, at, turns in raw_sessions:
            bench_turns = []
            for t_idx, t in enumerate(turns):
                role = str(t.get("role") or "user")
                text = str(t.get("content") or t.get("text") or "")
                bench_turns.append(
                    BenchTurn(role, text, at + timedelta(seconds=TURN_SPACING_SECONDS * t_idx))
                )
                if t.get("has_answer"):
                    answer_turns.append(text)
            sessions.append(BenchSession(sid, at, tuple(bench_turns)))

        histories[qid] = BenchHistory(qid, tuple(sessions))
        abstention = bool(entry.get("abstention")) or "_abs" in qid
        questions.append(
            BenchQuestion(
                id=qid,
                history_id=qid,
                question_type=str(entry.get("question_type") or "expertise-accumulation"),
                question=str(entry["question"]),
                answer=str(
                    entry["answer"]
                    if entry.get("answer") is not None
                    else entry.get("rubric") or ""
                ),
                as_of=str(entry.get("question_date") or "") or None,
                abstention=abstention,
                evidence_sessions=tuple(str(x) for x in (entry.get("answer_session_ids") or ())),
                evidence_turns=tuple(answer_turns),
            )
        )

    return Benchmark(
        name="longmemeval_v2",
        variant="v2",
        histories=histories,
        questions=tuple(questions),
        source=f"{file.name} ({file.stat().st_size} bytes)",
        sha256=_file_digest(file),
    )


def longmemeval_v2_answer_prompt(
    question: str,
    as_of: str | None,
    items: Sequence[PromptItem],
    *,
    history: str | None = None,
) -> str:
    """Reader prompt for LongMemEval-V2 expertise accumulation tasks."""
    from robothor.memory.eval_bench_data import render_sessions

    text = render_sessions(items) if history is None else history
    return (
        "I will give you multi-session chat history containing accumulated user expertise, "
        "procedures, and updates. Answer the question accurately using the most current "
        "accumulated knowledge.\n\n\nHistory Chats:\n\n"
        f"{text or '(no history)'}\n\nCurrent Date: {as_of or ''}\n"
        f"Question: {question}\nAnswer:"
    )


def longmemeval_v2_judge_prompt(q: BenchQuestion, response: str) -> str:
    """Judge prompt for LongMemEval-V2 responses."""
    if q.abstention:
        return (
            "I will give you an unanswerable question, an explanation, and a model response. "
            "Answer yes if the model correctly identifies the question as unanswerable. "
            "Otherwise answer no.\n\n"
            f"Question: {q.question}\n\nExplanation: {q.answer}\n\n"
            f"Model Response: {response}\n\n"
            "Does the model correctly identify the question as unanswerable? Answer yes or no only."
        )
    return (
        "I will give you a question about accumulated expertise across sessions, a correct "
        "answer or rubric, and a model response. Answer yes if the response includes all "
        "required accumulated knowledge without relying on superseded instructions. "
        "Otherwise answer no.\n\n"
        f"Question: {q.question}\n\nCorrect Answer: {q.answer}\n\n"
        f"Model Response: {response}\n\n"
        "Is the model response correct? Answer yes or no only."
    )


def longmemeval_v2_label(judge_output: str) -> bool:
    """Parse yes/no label from a LongMemEval-V2 judge response."""
    return (
        re.fullmatch(r"yes[.!]?", _THINK_RE.sub("", judge_output or "").strip().casefold())
        is not None
    )


# --------------------------------------------------------------------------- #
# AMA-Bench (long agent trajectory memory)
# --------------------------------------------------------------------------- #


def _format_trajectory_step(step: dict[str, Any]) -> str:
    parts: list[str] = []
    if step.get("step_id") is not None:
        parts.append(f"[{step['step_id']}]")
    if step.get("thought"):
        parts.append(f"Thought: {step['thought']}")
    if step.get("action") or step.get("tool"):
        action = step.get("action") or step.get("tool")
        parts.append(f"Action: {action}")
    if step.get("content"):
        parts.append(str(step["content"]))
    if step.get("observation"):
        parts.append(f"Observation: {step['observation']}")
    return " ".join(parts).strip() or "(empty step)"


def load_ama_bench(path: str | Path) -> Benchmark:
    """Load an AMA-Bench JSON dataset of agent trajectories and QA items."""
    from robothor.memory.eval_bench_data import (
        TURN_SPACING_SECONDS,
        BenchHistory,
        Benchmark,
        BenchQuestion,
        BenchSession,
        BenchTurn,
        exchange_turn_ids,
    )

    file = Path(path)
    data = json.loads(file.read_text(encoding="utf-8"))
    histories: dict[str, BenchHistory] = {}
    question_ids: set[str] = set()
    questions: list[BenchQuestion] = []
    base_clock = datetime(2026, 1, 1, tzinfo=UTC)

    for idx, entry in enumerate(data):
        tid = str(entry.get("trajectory_id") or entry.get("episode_id") or f"traj-{idx}")
        if tid in histories:
            raise ValueError(f"duplicate history ID {tid!r}")
        steps = list(entry.get("steps") or entry.get("events") or [])
        turns: list[BenchTurn] = []
        step_text_by_id: dict[str, str] = {}
        step_index: dict[str, int] = {}
        start_at = (
            _parse_any_timestamp(
                str(steps[0].get("timestamp") or steps[0].get("at") or ""),
                base_clock + timedelta(days=idx),
            )
            if steps
            else base_clock + timedelta(days=idx)
        )
        for s_idx, step in enumerate(steps):
            at = _parse_any_timestamp(
                str(step.get("timestamp") or step.get("at") or ""),
                start_at + timedelta(seconds=TURN_SPACING_SECONDS * s_idx),
            )
            role = str(step.get("role") or step.get("actor") or "assistant")
            norm_role = "user" if role == "user" else "assistant"
            text = _format_trajectory_step(step)
            if step.get("step_id") is not None:
                step_id = str(step["step_id"])
                if step_id in step_text_by_id:
                    raise ValueError(f"duplicate evidence step {step_id!r}")
                step_text_by_id[step_id] = text
                step_index[step_id] = s_idx
            turns.append(BenchTurn(norm_role, text, at))

        # Match the source conversation. Independent single-turn sessions
        # would silently drop short fragments from the segment index.
        session = BenchSession(tid, start_at, tuple(turns))
        histories[tid] = BenchHistory(tid, (session,))
        turn_ids = exchange_turn_ids(session)

        qa_items = entry.get("qa") or entry.get("questions") or []
        for q_idx, qa in enumerate(qa_items):
            local_id = qa.get("question_id")
            if local_id is None:
                local_id = qa.get("id")
            qid = f"{tid}:{local_id if local_id is not None else q_idx}"
            # The cache key includes the rendered question ID. Check the
            # final string even when delimiters occur inside the source IDs.
            if qid in question_ids:
                raise ValueError(f"duplicate question ID {qid!r}")
            question_ids.add(qid)
            qtype = str(qa.get("question_type") or qa.get("category") or "causal-trace")
            abstention = (
                bool(qa.get("abstention")) or qtype == "abstention" or "_abs" in str(local_id or "")
            )
            ev_steps = [str(x) for x in (qa.get("evidence_steps") or ())]
            if not abstention and not ev_steps:
                raise ValueError(f"missing evidence steps for {qid}")
            if any(s not in step_text_by_id for s in ev_steps):
                raise ValueError(f"unknown evidence step for {qid}")
            unique_steps = tuple(dict.fromkeys(ev_steps))
            ev_turns = tuple(step_text_by_id[s] for s in unique_steps)
            questions.append(
                BenchQuestion(
                    id=qid,
                    history_id=tid,
                    question_type=qtype,
                    question=str(qa["question"]),
                    answer=str(qa["answer"]) if qa.get("answer") is not None else "",
                    abstention=abstention,
                    evidence_sessions=(tid,),
                    evidence_unit="step",
                    evidence_turns=ev_turns,
                    evidence_turn_ids=tuple(turn_ids[step_index[s]] for s in unique_steps),
                )
            )

    return Benchmark(
        name="ama_bench",
        variant="trajectory",
        histories=histories,
        questions=tuple(questions),
        source=f"{file.name} ({file.stat().st_size} bytes)",
        sha256=_file_digest(file),
    )


def ama_bench_answer_prompt(question: str, items: Sequence[PromptItem]) -> str:
    """Reader prompt for AMA-Bench agent trajectory QA."""
    body = "\n\n".join(f"[{i.date or 'step'}] {i.text}" for i in items) or "(no trajectory)"
    return (
        "Below is an agent execution trajectory with actions and observations. "
        "Return only the answer based strictly on the trajectory. If the "
        'trajectory does not contain the answer, reply exactly "Not mentioned".\n\n'
        f"Trajectory:\n{body}\n\nQuestion: {question}\nAnswer:"
    )


def ama_bench_score(q: BenchQuestion, prediction: str) -> float:
    """Local trajectory screen with partial token F1 for multi-token answers."""
    if q.abstention:
        return 1.0 if _looks_like_abstention(prediction) else 0.0
    return _answer_match(prediction, q.answer, partial=True)


# --------------------------------------------------------------------------- #
# NoLiMa (recall without lexical/keyword overlap)
# --------------------------------------------------------------------------- #


def measure_lexical_overlap(query: str, needle: str) -> float:
    """Jaccard-like share of content words in ``query`` that appear in ``needle``."""
    q_words = {w for w in _WORD_RE.findall(query.lower()) if w not in _STOPWORDS}
    n_words = {w for w in _WORD_RE.findall(needle.lower()) if w not in _STOPWORDS}
    if not q_words:
        return 0.0
    return len(q_words & n_words) / len(q_words)


def load_nolima(path: str | Path) -> Benchmark:
    """Load a NoLiMa non-lexical recall JSON dataset."""
    from robothor.memory.eval_bench_data import (
        TURN_SPACING_SECONDS,
        BenchHistory,
        Benchmark,
        BenchQuestion,
        BenchSession,
        BenchTurn,
    )

    file = Path(path)
    data = json.loads(file.read_text(encoding="utf-8"))
    histories: dict[str, BenchHistory] = {}
    questions: list[BenchQuestion] = []
    base_clock = datetime(2026, 1, 1, tzinfo=UTC)

    for idx, entry in enumerate(data):
        qid = str(entry.get("id") or entry.get("question_id") or f"nolima-{idx}")
        if qid in histories:
            raise ValueError(f"duplicate history ID {qid!r}")
        haystack = entry.get("haystack") or entry.get("context") or []
        if isinstance(haystack, str):
            chunks = [haystack]
        else:
            chunks = [str(c) for c in haystack]
        needle = str(entry.get("needle") or "")
        at = base_clock + timedelta(days=idx)
        turns = tuple(
            BenchTurn("user", chunk, at + timedelta(seconds=TURN_SPACING_SECONDS * c_idx))
            for c_idx, chunk in enumerate(chunks)
        )
        histories[qid] = BenchHistory(qid, (BenchSession(qid, at, turns),))

        answer = str(entry["answer"]) if entry.get("answer") is not None else ""
        aliases = [str(a) for a in (entry.get("aliases") or ()) if str(a).strip()]
        packed_answer = " || ".join([answer, *aliases]) if aliases else answer
        qtype = str(entry.get("category") or entry.get("hop_type") or "non-lexical-recall")
        abstention = bool(entry.get("abstention")) or "_abs" in qid
        if not abstention and (
            not needle.strip() or sum(chunk.count(needle) for chunk in chunks) != 1
        ):
            raise ValueError(f"missing or ambiguous needle evidence for {qid}")
        questions.append(
            BenchQuestion(
                id=qid,
                history_id=qid,
                question_type=qtype,
                question=str(entry["question"]),
                answer=packed_answer,
                abstention=abstention,
                evidence_sessions=(qid,),
                evidence_unit="span",
                evidence_turns=(needle,) if needle else (),
            )
        )

    return Benchmark(
        name="nolima",
        variant="non_lexical",
        histories=histories,
        questions=tuple(questions),
        source=f"{file.name} ({file.stat().st_size} bytes)",
        sha256=_file_digest(file),
    )


def nolima_answer_prompt(question: str, items: Sequence[PromptItem]) -> str:
    """Reader prompt for NoLiMa non-lexical recall."""
    context = "\n\n".join(i.text for i in items) or "(no context)"
    return (
        "Read the following context passages and answer the question using only "
        "facts present in the context. Return only the answer. "
        'If the answer is absent, reply exactly "Not mentioned".\n\n'
        f"Context:\n{context}\n\nQuestion: {question}\nAnswer:"
    )


def nolima_score(q: BenchQuestion, prediction: str) -> float:
    """Deterministic scorer checking gold answer or any registered alias."""
    if q.abstention:
        return 1.0 if _looks_like_abstention(prediction) else 0.0
    return max((_answer_match(prediction, cand) for cand in q.answer.split("||")), default=0.0)


# --------------------------------------------------------------------------- #
# Experiment A (A0-A4 extraction matrix) & Experiment C (10 variants x 5 budgets)
# --------------------------------------------------------------------------- #

EXPERIMENT_A_ARMS: tuple[str, ...] = ("A0", "A1", "A2", "A3", "A4")


@dataclass(frozen=True)
class ExtractionArmSpec:
    arm: str
    name: str
    ingest_mode: str
    description: str


EXPERIMENT_A_MATRIX: dict[str, ExtractionArmSpec] = {
    "A0": ExtractionArmSpec(
        arm="A0",
        name="segments_only",
        ingest_mode="segments",
        description="Raw indexed conversation segments without LLM fact extraction.",
    ),
    "A1": ExtractionArmSpec(
        arm="A1",
        name="local_small_extract",
        ingest_mode="extract",
        description="Baseline local small-model fact extraction.",
    ),
    "A2": ExtractionArmSpec(
        arm="A2",
        name="serving_tier_extract",
        ingest_mode="extract",
        description="Serving-tier LLM fact extraction with pinned sampling.",
    ),
    "A3": ExtractionArmSpec(
        arm="A3",
        name="serving_tier_extract_provenance",
        ingest_mode="extract",
        description="Serving-tier extraction with bitemporal supersession and passage provenance.",
    ),
    "A4": ExtractionArmSpec(
        arm="A4",
        name="full_pipeline_consolidation",
        ingest_mode="extract",
        description="Extraction, conflict resolution, provenance linking, and consolidation.",
    ),
}


def build_extraction_matrix(
    *,
    benchmarks: Iterable[str] | None = None,
    arms: Sequence[str] = EXPERIMENT_A_ARMS,
) -> list[dict[str, Any]]:
    """Build deterministic Experiment A (A0-A4) extraction matrix cells."""
    chosen_benchmarks = tuple(benchmarks) if benchmarks is not None else list_benchmarks()
    cells: list[dict[str, Any]] = []
    for bench_name in chosen_benchmarks:
        if bench_name not in BENCHMARK_REGISTRY:
            raise ValueError(f"unknown benchmark {bench_name!r}")
        for arm_id in arms:
            if arm_id not in EXPERIMENT_A_MATRIX:
                raise ValueError(f"unknown extraction arm {arm_id!r}")
            spec = EXPERIMENT_A_MATRIX[arm_id]
            cells.append(
                {
                    "benchmark": bench_name,
                    "arm": spec.arm,
                    "name": spec.name,
                    "ingest_mode": spec.ingest_mode,
                    "description": spec.description,
                }
            )
    return cells


EXPERIMENT_MATRIX_VARIANTS: tuple[str, ...] = (
    "no_memory",
    "prod_tool_path",
    "keyword_only",
    "budget_filled_recall",
    "routed_recall",
    "original_passages",
    "facts_plus_passages",
    "targeted_multi_hop",
    "full_history",
    "evidence_only",
)

RECALL_TOKEN_BUDGETS: tuple[int, ...] = (500, 1000, 2000, 4000, 8000)
PROD_CHAR_CAP = 4000


@dataclass(frozen=True)
class ExperimentVariantSpec:
    name: str
    system_id: str
    needs_ingest: bool
    is_bound: bool
    description: str


EXPERIMENT_MATRIX: dict[str, ExperimentVariantSpec] = {
    "no_memory": ExperimentVariantSpec(
        name="no_memory",
        system_id="no_memory",
        needs_ingest=False,
        is_bound=True,
        description="Zero retrieved memory context (lower bound).",
    ),
    "prod_tool_path": ExperimentVariantSpec(
        name="prod_tool_path",
        system_id="search_memory_tool",
        needs_ingest=True,
        is_bound=False,
        description="Production search_memory tool path with 4,000-char cap.",
    ),
    "keyword_only": ExperimentVariantSpec(
        name="keyword_only",
        system_id="keyword_only",
        needs_ingest=True,
        is_bound=False,
        description="BM25/full-text lexical retrieval baseline.",
    ),
    "budget_filled_recall": ExperimentVariantSpec(
        name="budget_filled_recall",
        system_id="recall_budget",
        needs_ingest=True,
        is_bound=False,
        description="Equal-budget ranked recall filling up to target token budget.",
    ),
    "routed_recall": ExperimentVariantSpec(
        name="routed_recall",
        system_id="recall",
        needs_ingest=True,
        is_bound=False,
        description="Query-routed hybrid recall across memory legs.",
    ),
    "original_passages": ExperimentVariantSpec(
        name="original_passages",
        system_id="raw_verbatim",
        needs_ingest=True,
        is_bound=False,
        description="Dense + lexical retrieval directly over original verbatim passages.",
    ),
    "facts_plus_passages": ExperimentVariantSpec(
        name="facts_plus_passages",
        system_id="recall",
        needs_ingest=True,
        is_bound=False,
        description="Combined extracted facts plus grounded original passage excerpts.",
    ),
    "targeted_multi_hop": ExperimentVariantSpec(
        name="targeted_multi_hop",
        system_id="recall_with_graph",
        needs_ingest=True,
        is_bound=False,
        description="Multi-hop graph and iterative bridge retrieval.",
    ),
    "full_history": ExperimentVariantSpec(
        name="full_history",
        system_id="full_history",
        needs_ingest=False,
        is_bound=True,
        description="Complete session history in chronological order.",
    ),
    "evidence_only": ExperimentVariantSpec(
        name="evidence_only",
        system_id="evidence_only",
        needs_ingest=False,
        is_bound=True,
        description="Oracle evidence sessions only (answering ceiling).",
    ),
}


def count_tokens_exact(text: str, *, encoding_name: str = "cl100k_base") -> int:
    """Count tokens using tiktoken when available, else a deterministic subword proxy."""
    if not text:
        return 0
    try:
        import tiktoken

        enc = tiktoken.get_encoding(encoding_name)
        return len(enc.encode(text))
    except Exception:  # noqa: BLE001 - optional dependency fallback
        return len(re.findall(r"\w+|[^\w\s]", text))


def measure_context_budget(
    text: str,
    *,
    token_budget: int,
    prod_char_cap: int = PROD_CHAR_CAP,
) -> dict[str, Any]:
    """Measure actual tokenizer count alongside the 4-char estimate and production char cap."""
    from robothor.memory.block_budget import estimate_tokens

    chars = len(text)
    actual = count_tokens_exact(text)
    estimated = estimate_tokens(text)
    return {
        "token_budget": token_budget,
        "actual_tokens": actual,
        "estimated_tokens": estimated,
        "char_count": chars,
        "prod_char_cap": prod_char_cap,
        "exceeds_prod_char_cap": chars > prod_char_cap,
        "within_token_budget": actual <= token_budget,
    }


def build_experiment_matrix(
    *,
    benchmarks: Iterable[str] | None = None,
    variants: Sequence[str] = EXPERIMENT_MATRIX_VARIANTS,
    budgets: Sequence[int] = RECALL_TOKEN_BUDGETS,
    prod_char_cap: int = PROD_CHAR_CAP,
) -> list[dict[str, Any]]:
    """Build deterministic Experiment C matrix cells across benchmarks, variants, and budgets."""
    chosen_benchmarks = tuple(benchmarks) if benchmarks is not None else list_benchmarks()

    cells: list[dict[str, Any]] = []
    for bench_name in chosen_benchmarks:
        if bench_name not in BENCHMARK_REGISTRY:
            raise ValueError(f"unknown benchmark {bench_name!r}")
        for variant_name in variants:
            if variant_name not in EXPERIMENT_MATRIX:
                raise ValueError(f"unknown experiment variant {variant_name!r}")
            spec = EXPERIMENT_MATRIX[variant_name]
            cells.extend(
                {
                    "benchmark": bench_name,
                    "variant": variant_name,
                    "system_id": spec.system_id,
                    "token_budget": int(budget),
                    "prod_char_cap": prod_char_cap,
                    "needs_ingest": spec.needs_ingest,
                    "is_bound": spec.is_bound,
                }
                for budget in budgets
            )
    return cells
