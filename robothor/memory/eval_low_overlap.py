"""Original held-out challenge for two-hop recall with zero second-hop word overlap.

These cases are authored for Genus memory evaluation. They do not reuse the
generated world, its paraphrase twins, or a third-party benchmark. Each chain
has a link fact, a separate answer fact, and a tempting unrelated fact.
Keep this fixed set out of tuning runs; its ``held_out_v1`` variant is a
release check, not a source of retrieval rules.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

from robothor.memory.eval_bench_data import (
    BenchHistory,
    Benchmark,
    BenchQuestion,
    BenchSession,
    BenchTurn,
)

# id, question, first link, second-hop answer, distractor, exact answer
_HELD_CHAINS: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "harbor",
        "Which harbor hosted Nera's workshop launch?",
        "Nera's workshop is managed by Kestrel Foundry.",
        "Kestrel Foundry opened in Aster Quay.",
        "Lena's workshop opened in Frostmere Port.",
        "Aster Quay",
    ),
    (
        "livery",
        "What hue signals Milo's freight partner?",
        "Milo's freight partner is Sable Cartage.",
        "Sable Cartage uses cobalt livery.",
        "Timo's freight partner uses amber paint.",
        "cobalt",
    ),
    (
        "opening",
        "At what hour does Aria's archive vendor open?",
        "Aria's archive vendor is Bloom Ledger.",
        "Bloom Ledger begins service at 07:40.",
        "Orin's archive vendor starts at 09:15.",
        "07:40",
    ),
    (
        "repair",
        "Which town houses Vela's repair firm?",
        "Vela's repair firm is Copper Wren.",
        "Copper Wren operates from Larchford.",
        "Juno's repair firm works in Millhaven.",
        "Larchford",
    ),
    (
        "inspector",
        "Who inspects Juno's field team?",
        "Juno's field team reports to Osric Vale.",
        "Osric Vale is audited by Tala Reed.",
        "Aria's field team is inspected by Beren Moss.",
        "Tala Reed",
    ),
    (
        "material",
        "What material did Orin's packaging contractor switch to?",
        "Orin's packaging contractor is Mint Kite.",
        "Mint Kite adopted hemp fiber.",
        "Nera's packaging contractor adopted bamboo sheet.",
        "hemp fiber",
    ),
    (
        "route",
        "Which route serves Ada's courier?",
        "Ada's courier is Blue Finch.",
        "Blue Finch travels the Lantern Loop.",
        "Milo's courier travels the Willow Ring.",
        "Lantern Loop",
    ),
    (
        "remit",
        "What day does Timo's payroll vendor remit?",
        "Timo's payroll vendor is Slate Harbor.",
        "Slate Harbor sends funds on Thursdays.",
        "Vela's payroll vendor sends funds on Tuesdays.",
        "Thursdays",
    ),
)

_DEV_CHAINS: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "island",
        "Which island houses Sora's intake provider?",
        "Sora's intake provider is Juniper Relay.",
        "Juniper Relay maintains its hub on Osper Isle.",
        "Bram's intake provider keeps offices on Vell Island.",
        "Osper Isle",
    ),
    (
        "spice",
        "What spice flavors Kian's meal contractor?",
        "Kian's meal contractor is Amber Fold.",
        "Amber Fold blends cardamom into its menu.",
        "Elin's meal contractor blends saffron into its menu.",
        "cardamom",
    ),
    (
        "ferry",
        "At what minute does Elin's ferry operator depart?",
        "Elin's ferry operator is Silver Reeve.",
        "Silver Reeve leaves at 06:25.",
        "Sora's ferry operator leaves at 08:05.",
        "06:25",
    ),
    (
        "supervisor",
        "Who supervises Bram's calibration shop?",
        "Bram's calibration shop is Lumen Bracket.",
        "Lumen Bracket answers to Reyna Cole.",
        "Mira's calibration shop answers to Pavel Dorn.",
        "Reyna Cole",
    ),
    (
        "fabric",
        "Which fabric did Mira's banner supplier choose?",
        "Mira's banner supplier is Willow Knoll.",
        "Willow Knoll selected ramie cloth.",
        "Kian's banner supplier selected flax canvas.",
        "ramie cloth",
    ),
    (
        "planet",
        "What planet names Odo's data center cluster?",
        "Odo's data center cluster is managed by Moss Circuit.",
        "Moss Circuit uses Neptune as the codename.",
        "Bram's data center cluster uses Saturn as its codename.",
        "Neptune",
    ),
)


def build_low_overlap_challenge() -> Benchmark:
    """Return a deterministic, independently authored held-out Benchmark."""
    return _build_challenge(_HELD_CHAINS, variant="held_out_v1", prefix="low-held")


def build_low_overlap_dev_challenge() -> Benchmark:
    """Return separate development cases for runner checks and tuning."""
    return _build_challenge(_DEV_CHAINS, variant="dev_v1", prefix="low-dev")


def _build_challenge(
    chains: tuple[tuple[str, str, str, str, str, str], ...],
    *,
    variant: str,
    prefix: str,
) -> Benchmark:
    histories: dict[str, BenchHistory] = {}
    questions: list[BenchQuestion] = []
    start = datetime(2026, 1, 5, tzinfo=UTC)
    for index, (key, query, link, bridge, distractor, answer) in enumerate(chains):
        qid = f"{prefix}-{index + 1:02d}-{key}"
        at = start + timedelta(days=index * 3)
        sessions = tuple(
            BenchSession(
                id=f"{qid}-{step}",
                at=at + timedelta(days=offset),
                turns=(BenchTurn("user", text, at + timedelta(days=offset)),),
            )
            for step, offset, text in (
                ("link", 0, link),
                ("answer", 1, bridge),
                ("distractor", 2, distractor),
            )
        )
        histories[qid] = BenchHistory(qid, sessions)
        questions.append(
            BenchQuestion(
                id=qid,
                history_id=qid,
                question_type="low_overlap",
                question=query,
                answer=answer,
                evidence_sessions=(sessions[0].id, sessions[1].id),
                evidence_turns=(link, bridge),
            )
        )
    digest = hashlib.sha256(json.dumps(chains, ensure_ascii=False).encode("utf-8")).hexdigest()
    return Benchmark(
        name="low_overlap_challenge",
        variant=variant,
        histories=histories,
        questions=tuple(questions),
        source=f"genus-original-{variant}",
        sha256=digest,
    )
