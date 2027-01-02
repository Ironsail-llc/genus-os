# Memory System

The memory system is Genus OS's core — a multi-store architecture where facts are extracted, deduplicated, scored, clustered into episodes, abstracted into procedures, and organized into a knowledge graph. Memory decays, strengthens, gets superseded, consolidates, and — when agents act on it unsuccessfully — self-invalidates.

## Stores

| Store | Purpose |
|-------|---------|
| `memory_facts` | Atomic distilled facts with lifecycle scoring (importance, decay, outcome_failures) |
| `memory_entities` | Knowledge graph nodes (person, project, tech, …) |
| `memory_relations` | Knowledge graph edges (uses, works_at, manages, …) |
| `memory_mentions` | Which entity each fact mentions, by id (see [Graph schema](#graph-schema)) |
| `memory_relation_evidence` | Every fact that supports an edge |
| `memory_resolution_decisions` | Each decision that a name in a fact refers to an entity |
| `memory_insights` | LLM-discovered cross-domain connections |
| `memory_episodes` | Time-bucketed event clusters (added 2026-04) |
| `memory_procedures` | Skill library — named playbooks with success/failure tracking (added 2026-04) |
| `memory_vault` | Verbatim Knowledge Vault — exact reference data, never paraphrased (added 2026-05, RIP 12) |
| `vault_access_log` | Audit trail for every Knowledge Vault value read (added 2026-05) |
| `memory_intents` | Prospective/intent memory — standing objectives the operator works toward (added 2026-05, RIP 14) |
| `agent_memory_blocks` | Named text blocks (persona, user_profile, preferences, self_model, …) |
| `agent_breadcrumbs` | 7-day cross-run scratchpad per agent (added 2026-04) |
| `chat_messages` | Verbatim conversation turns with embeddings + 90-day TTL (added 2026-04) |
| `memory_segments` | Raw conversation split into topical segments, vector + keyword indexed, same 90-day TTL (added 2026-11) |
| `memory_segment_windows` | Each segment's exchanges (a user turn and its reply, a long one in small overlapping windows), vector + keyword indexed; what conversation recall searches and returns. No tenant or scope of their own: read by their segment's, deleted with it |
| `fact_access_log` | Per-run retrieval audit for outcome attribution (added 2026-04) |
| `ingested_items` | Dedup tracking (content hash per source+item+tenant) |
| `ingestion_watermarks` | Per-source progress and error tracking |

All embedding columns are `vector(1024)` with HNSW indexes (m=16, ef_construction=200).
The embedding client (`robothor/llm/ollama.py`) checks every vector it receives
against that width: an empty or mis-sized vector is retried once, then raises
`InvalidEmbeddingError`, naming the model and both widths, before any SQL runs.
It is an `httpx.HTTPError`, so search degrades to keyword-only on it exactly as it
does when the embedding service is unreachable, and a write fails without storing.
Active-row **partial** HNSW indexes (`idx_*_active`, migrations 073/074) keep
superseded vectors out of the candidate budget. Every pooled connection gets
an **iterative index scan** at checkout (`hnsw.iterative_scan=relaxed_order`,
`ANN_ITERATIVE_SCAN_MODE` in `robothor/db/connection.py`, which records why
relaxed rather than strict order). Without it, a search under a narrow tenant
or person filter spends the candidate budget on other rows and comes back
with fewer rows than exist. Relaxed order may return rows slightly out of
distance order, so the fact vector leg re-sorts by similarity before ranking.
Every vector search also applies `robothor/memory/vector_tuning.py`
`apply_hnsw_session(cur)`: `hnsw.ef_search=100`, and with
`MEMORY_HNSW_ITERATIVE=1` the same scan mode again inside the transaction
plus `hnsw.max_scan_tuples` (20000).

## Retrieval

`search_facts(query, …)` ranks every source through one path. The contract a
source ("leg") implements is in `robothor/memory/recall.py`.

1. **Legs.** Each returns `Candidate`s, best first, up to `max(30, limit × 3)`:
   - `vector` — HNSW cosine over `memory_facts`. The query is embedded with the
     instruction the embedding model expects on queries
     (`Instruct: …\nQuery:…` for Qwen3-Embedding); stored documents are
     embedded bare, so nothing is re-embedded.
   - `keyword` — PostgreSQL full text (`websearch_to_tsquery`, GIN index on
     `tsv`), scored by `ts_rank_cd` with length normalisation into 0..1. It
     requires every term first and falls back to any term when that matches
     nothing, so a natural-language question still finds the fact that shares
     most of its words. The first pass reads the query in web-search syntax:
     `"quoted words"` match as a phrase, `-word` excludes, and `or` is an
     operator.
   - `graph` (**off by default**; `include_graph=True`) — graph activation
     from the entities the query names and the entities the top hits mention,
     the facts it reaches ranked by what the question means (see
     [Associative recall](#associative-recall) and
     [What the graph leg returns](#what-the-graph-leg-returns)). Off because
     it has not yet passed every stratum: see
     [Is the graph leg on?](#is-the-graph-leg-on).
   - `entity_expansion` (`expand_entities`; with the graph leg on, only when it
     returned nothing) — facts about entities related to the top hits'
     entities.
   - `segment` (`include_segments`, **on by default**) — raw conversation,
     as the windows of its segments from `search_windows` (see
     [Turn windows](#turn-windows)), kind `segment`; the
     store fuses its own dense and keyword legs and enters as this one leg.
     Entering them as two legs was measured and rejected: at full weight
     segments took about half of the reranker's head in the fact strata of
     the memory evaluation's world and pushed out the facts that answer
     multi-hop and point-in-time questions; at half weight a segment only one
     leg found was halved, and conversation evidence fell out of the context
     tail. A segment buried under many facts reaches the reranker through
     the head rule in step 3 instead. Each
     row is one window, at most 1,200 characters: the reranker reads its
     whole text and the row's `fact_text` is that same text, so what was
     scored is what is returned. (It used to read a 1,200-character excerpt
     of a segment of up to 4,000 while the row returned all of it.) The
     shared formatter (`recall.row_text`) opens a conversation row with the
     day it was said, `(said 2024-08-12) ` (`recall.said_label`), so two
     windows of one subject show which is the later; packing counts it.
     Fact rows carry no date in their text: a date on fact rows made the
     answer model prefer the latest-dated row whatever it was about. Which
     windows come back depends on the reader:
     `reader_person_id`, `reader_user_id` and `room_ids`, applied on every
     call. A caller that names no reader gets no private conversation at all.
     A keyword-only segment row has no `similarity` key (there is no cosine).
   - `insight`, `episode`, `chat_turn` (`include_insights`,
     `include_episodes`, `include_chat_turns`). These stores cannot filter by
     person, so a restricted data scope leaves them out. The dense-only
     `chat_turn` leg also does not run while the `segment` leg is on, even when
     asked for: both read the same conversation, and the segment leg adds a
     keyword leg and the reader rule. `search_chat_turns` itself is unchanged.
     The `segment` leg can filter by person, so it stays on under a restricted
     scope, read by the same reader as the fact legs, which the scope only
     narrows.
2. **Fusion** — reciprocal rank fusion over every leg, k=60 (`fuse`), weighted
   by `LEG_WEIGHTS`; each row records its rank in every leg that found it
   (`leg_ranks`). The `graph` leg has weight 0: it reaches through what the
   other legs found, and lifting those rows into the reranker's head pushed
   the right fact out. It contributes through its reserved places.
3. **Reranker** (Qwen3-Reranker-0.6B, local) — on by default, off with
   `MEMORY_RERANK_ENABLED=0`. It scores the first 16 fused candidates
   (`MEMORY_RERANK_MAX_CANDIDATES`) with a graded relevance in 0..1: the
   probability of "yes" against "no", read from the top 20 logprobs Ollama
   returns. When one of the two is not listed, its logprob is bounded by the
   lowest one listed, so a confident answer still gets a graded score. (An
   Ollama without logprobs gives 1 or 0.) Candidates are ordered by that
   score alone, whichever leg found them. A question about a subject that
   many extracted facts name fills the scored head with facts both fact legs
   found, and the segment that holds the answer fuses below it. So when the
   head holds no segment at all, the first `facts.JUDGED_ROWS` (3)
   conversation rows that add evidence (rows of the fused list whose words,
   less the pool's framing words, are not all in the head's rows) are scored
   as more pairs (`facts._segments_to_judge`): a window is one exchange, and
   look-alike conversations (another company's note of the same shape)
   rank beside the right one, so the first window past the head was often
   the wrong one. Each judged relevant takes one of the head's last places,
   best score first. Framing words are those in at least a
   quarter of the pool's conversation rows (`facts.FRAMING_SHARE`): role
   labels and acknowledgements, found from the pool itself. A one-line
   exchange that only restates a head fact is skipped: judged in, it took a
   place and the near-duplicate rule then dropped the fact it restates. A row
   that holds a head fact and says more (an old value and the new one) is
   still judged. It
   takes a place only when judged relevant (score at least
   `reranker.RELEVANT_SCORE`, 0.5), and that place is the head's last
   (`facts._last_in_head`), whatever its score: read first, it made the
   answer model abstain, and its fused rank is past what the context holds.
   Otherwise it is dropped and the result is exactly what it is without it. A segment the head already holds costs
   nothing extra. With the reranker unavailable, or every pair failing,
   nothing is judged and the fused order stands exactly as without the rule:
   the segment stays at its fused place.
   On any reranker error the fused
   order stands, unscored; with the reranker unavailable the rows come back
   unscored too. Neither is silent: a fallback logs a WARNING each time, an
   unavailable reranker logs one until it is back, and both are counted
   (`robothor.rag.reranker.rerank_stats()`: `scored`, `fell_back`,
   `unavailable`), since the rows look like a normal result.
4. **Blend** — `relevance` (the rerank score, or `10 / (10 + fused rank)` when
   there is none — one 0..1 scale for every leg; cosine similarity is not used)
   + recency + importance + utility (`BLEND_WEIGHTS`; utility took the weight
   raw access count had). Supersession demotion in the blend is off by
   default (`MEMORY_TEMPORAL_COHERENCE`) and touches `decision` facts only; a
   changed value is ordered after the blend instead (step 8). Then
   near-duplicates are dropped, here and in the head, the reserved picks and
   the budget fill: a row whose words overlap a kept row's by 75% or more, or
   contain or are inside them, whatever the two rows' kinds. A fact is a
   summary of the conversation it came from, so a fact and its segment often
   collapse to whichever ranks first. Comparing rows only within their kind,
   and dropping only the contained row across kinds, were both measured and
   rejected: the duplicates they kept pushed the conversation evidence for
   point-in-time and multi-hop questions out of the context (held-out
   point_in_time 31 to 26 and 25 of 40). Which of the pair survives: the
   higher-ranked one, except between a fact and a conversation row, where
   the fact survives in the better place (`facts._survivor`), the curated
   form, which a one-line window restating it and scoring a little higher
   used to remove. The conversation row survives instead when it is newer
   than the fact (the day it was said against the day the fact was
   recorded) and names a value the fact lacks, a number or a name
   (`facts._value_tokens`: a word with a digit, or a capitalised word that
   does not open a sentence): the `update` shape, an old value restated
   beside a new one, where the fact is the older value. Wording alone, a
   lead-in ("For the record:") and an acknowledgement, is not saying more: a
   fact told again later keeps the fact, not a dated copy of it. With a date
   missing, the fact survives. The budget fill's tail keeps the
   earlier rule: a tail row never replaces a head row.
5. **Reserved places** — a leg named in `RESERVED_PLACES` (`facts.py`) keeps
   reserved rows whenever it returned anything, chosen by its own score:
   `graph` 2, `entity_expansion` 1. A related-but-not-similar fact is exactly
   what a query-document reranker discards.
   - **The graph leg** (`recall.BEST_ROW_LEGS`) keeps its best two rows and
     adds them *after* the ranked head: they never replace a head row. A
     graph row the head already holds counts as one of the two, and a weaker
     one the head holds uses up none. A search with the graph leg therefore
     returns at most `limit + 2` rows. Its head is the ranked top `limit`, and
     graph rows never take one of its places (when the head is shorter than
     `limit`, the graph's rows follow it directly). The graph's candidates are
     in the pool the head is ranked from, so the head is not guaranteed
     identical to a search without the graph; in measurement it almost always
     is.
   - **Every other leg** (`entity_expansion`) keeps the earlier rule, so the
     default search is unchanged: any of its rows in the head holds its place,
     and its picks take the head's last places, at most `(limit - 1) // 2` in
     total (none at a `limit` of 1 or 2), never the top result.
   - No reserved pick is ever a near-duplicate of a row already returned.
   - **Callers.** Every caller of `search_facts` reads the rows it gets,
     except the RIP 15 router (`router.recall`), which re-fuses its stores and
     cuts the result to `limit`: on that path a graph row that follows the
     head is usually cut. Where the router re-orders the head by recency (a
     "most recent" question), a row only the graph leg found is left out of
     that sort and stays after the head. The router's recall context cap
     (4,000 characters by default) and the engine's tool-output cap bound the
     text either way.
6. **Budget fill** — the reranker returns only the rows it scored (16), so
   the rest of the fused list follows in fused order, unscored, up to
   `limit` rows in all, skipping near-duplicates of rows already returned.
   The order is the ranked head, then the graph leg's rows when that leg is
   on, then this tail; the graph's rows count towards `limit` here, so the
   tail never makes a result longer than the graph leg alone would. The reranker
   still scores only its head, so its cost does not grow. Every row comes from
   the same filtered legs, so the tenant, scope, trust and private-reader
   rules are the same for the tail as for the head.
7. **Entity-aware tail** (`robothor/memory/tail_entities.py`) — the tail
   leaves out a row about a different person or company that shares a name
   with one the question names. The question's entities are the ones recall's
   seed linking resolves (`activation.seeds_from_text`: strong keys, or a full
   name or alias of exactly one shared node, never a single token). A tail fact
   is dropped when it is linked (its mentions, else its `entities` names) to an
   entity of the same kind sharing a name token with a named one, and it is not
   also linked to a named entity: a person through a given or family name token
   (honorifics such as "Dr." ignored), a company through a distinctive token
   (generic company words such as "Systems" or "Inc" ignored). A name of
   unknown type is held only against named people. Rows about the named entity,
   about entities with no shared token, with no links, or under a question that
   names no resolvable person or company are kept; a first-name-only link never
   counts as a different person. The rule covers every unscored row, the
   reserved picks of the graph and expansion legs as well as the tail; only the
   ranked head is exempt. It runs off the loop, makes no model call, and only
   ever removes rows the caller already holds; on a failure nothing is left out
   and the failure is logged.
8. **Changed values** — a fact closed by a value change (see
   [Changed values](#changed-values)) never outranks, and never appears
   without, the fact that replaced it. Default recall (`active_only=True`)
   still ranks active facts only; after ranking, each current row that
   replaced a value is followed by that earlier row. With `active_only=False`
   a closed row moves directly after its current row, which takes its place
   when it was not ranked. The contract: at most `limit` ranked rows (plus the
   graph's 2), then at most `bitemporal.MAX_EARLIER_ROWS` (3) extra rows,
   earlier values and current rows brought in, which never displace a ranked
   row. An earlier row is read by primary key through the same tenant, scope
   and reader filters, never once the operator forgot it, and is dropped when
   it near-duplicates another fact (not its own current row, which a reversal
   repeats word for word); a conversation window restating it does not drop
   it, as between a fact and a conversation row the fact survives. It has the full row shape with its scores
   explicitly null, its current row's `leg_ranks` and `budget_tail`, and
   `earlier_of` (the current row's id), `superseded: true`, `superseded_at`,
   `superseded_reason` and `superseded_by`. `recall.row_text` reads it as
   `Earlier value, replaced 2026-05-01: Alice lives in Boston.`, so every
   surface (the `search_memory` tool on both paths, MCP, deep reason)
   labels it, and the tool and MCP rows carry the four fields. Packing
   (`recall.within_context_cap`) and the RIP 15 router set earlier rows
   aside, pack, re-sort and cut the ranked rows, then put each earlier row
   back directly after its current row if that row survived and the
   remaining budget holds it (`recall.split_earlier` / `attach_earlier`).

Every leg shares `limit`. The `search_memory` tool fills the recall context
cap, the setting `ROBOTHOR_MEMORY_RECALL_CONTEXT_CHARS` (default 4,000
characters, `recall.RECALL_CONTEXT_CHARS`, the cap the routed path already
applied; read once per process, see
[the configuration reference](reference/configuration.md)), on both paths: with no `limit` it
asks for up to `RECALL_FILL_ROWS` (50) rows; a `limit` the caller names bounds
the rows and is itself bounded by `RECALL_FILL_ROWS`. Rows are packed by one
rule, `recall.pack_within`, on every path (both tools, the routed path and the
eval): a row that does not fit in what is left of the cap is skipped and a
later, smaller one may still go in, so one long conversation segment does not
stop the rows after it. Then, if at least `RECALL_MIN_CUT_CHARS` (300
characters, about 75 tokens: room for a fact with its context or one short
exchange) of the cap is still empty, the best-ranked skipped row is cut to
exactly that room, ends with ` [truncated]` (the row carries
`truncated: true`) and keeps its rank position. Every row the skipping kept
stays whole, and at most one row is cut; with less room left it stays empty.
(Skipping alone left room: a 2,100-character segment followed by
2,000-character ones packed to 2,100 of 4,000 characters.) A segment judged
in beside a head of facts (`judged_in`, see step 3) that does not fit whole is
cut to fit at the point it is reached, when at least the minimum remains,
instead of being skipped: skipped, the short facts after it took the room, and
a segment judged relevant never reached the context (16 head facts of 150
characters left 1,600; the fill used it). The eval packs it the same way, its
minimum in tokens. The top-ranked row
is never dropped: if it alone is over the cap it is cut to the cap, so a
result is never empty because its best row was long. Then two conversation
windows the context holds whole that are neighbours in one conversation are
joined into one row in the better one's place (`recall.pack_rows`,
`turn_windows.merge_neighbours`); joining after packing keeps a long exchange
in windows small enough to fit, and the joined row is no longer than the
two it replaces (but for the line break between two exchanges; when that one
character would take a full context over the cap, the rows stay apart). The eval sizes in tokens, uses the same minimum, 75 tokens,
and joins neighbours the same way (`eval_systems.recall_context`). On the routed path a temporal query
re-sorts the head by recency; the tail stays behind it.
MCP `search_memory` follows the same rule (`recall.recall_limit` and
`recall.within_context_cap`); it names no reader, so it reads shared rows
only.
Warm-up is unchanged: its entity context never used the reranked head and
already fills its own 1,000-character section.

#### What the budget fill measured

Answer-and-judge on the eval world (seed 1, full), 40 cases per stratum, at
the tool's real cap (`--token-budget 1000`, 4,000 characters), on the code
with the review fixes, each run paired case by case with recall before the
budget fill (head only, run fresh at the same cap) under the same answer
model; judge `qwen3:8b`, its validation 100% / 99.6% on every run. The
held-out split had been seen once before these fixes, so its runs here are a
regression check on already-seen data, not a fresh test. The pairing covers
the eight strata both trees have; `multi_hop_paraphrase` (from the graph
relevance change) has no head-only counterpart and is left out.

| Answer model, split | Before | Budget fill + entity-aware tail | Improved / regressed | Strata that block |
|---|---|---|---|---|
| `qwen3:32b`, dev | 48.1% | 65.6% (hard 47.9% → 68.8%) | 60 / 4 | none |
| `qwen3:32b`, held out | 48.8% | 62.8% (hard 47.5% → 65.0%) | 53 / 8 | none |
| `qwen3:8b`, dev | 52.8% | 66.6% (hard 48.3% → 68.8%) | 60 / 16 | none |
| `qwen3:8b`, held out | 51.6% | 62.5% (hard 45.8% → 61.7%) | 51 / 16 | none |

Every pooled and hard gain is significant (McNemar p < 0.001). A stratum
blocks when it regresses more than it improves at its own p < 0.20. With the
8B model the dev split's cross_tenant (1 / 3, p = 0.63) and long_tenure
(3 / 6, p = 0.51) are lower but do not block.

**The criterion, said plainly.** The change had to show a significant gain
with no stratum regressing on the default configuration, which answers with
the 8B model. It is met on the held-out split with both answer models and on
the dev split with the 32b model. Before the review fixes, on the dev split
with the default 8B model, it was NOT met: cross_tenant regressed (0 improved
/ 5 regressed, p = 0.06), paired with head-only recall from main at the eval's
2,048-token budget. On the fixed code, paired with head-only recall run fresh
at the cap, no stratum blocks there. The two dev 8B results differ in baseline
as well as code, so they are not the same comparison. Shipping is the
operator's decision.

The 32b answer model is the closer stand-in for production, whose agents
answer with models far stronger than the local 8B one; the 8B results stand
beside it. The cross_tenant losses seen with the 8B model kept the right fact
in the reranked head: the small model, given about 50 more rows, more often
picks a same-tenant distractor that today's shorter context also held. No
returned row ever belonged to another tenant, in any context of either split.
Raw detail rises from 0% to about 90% on both splits, and the context per
question from about 250 to about 1,000 tokens.

Retrieval latency per question, p50 / p95, from the same runs; the local
model server was shared with another evaluation throughout, so the absolute
figures are inflated and the comparison is between runs on that one machine:

| Answer model, split | Before | Budget fill + entity-aware tail |
|---|---|---|
| `qwen3:8b`, dev | 2,964 / 5,694 ms | 2,657 / 12,890 ms |
| `qwen3:8b`, held out | 1,381 / 2,598 ms | 3,198 / 9,768 ms |
| `qwen3:32b`, dev | 2,784 / 6,916 ms | 7,622 / 14,932 ms |
| `qwen3:32b`, held out | 5,003 / 10,384 ms | 7,252 / 15,235 ms |

The classic 267-case suite is unchanged (265 / 267). Returned rows keep their fields and add `kind`,
`leg_ranks`, `leg_scores`, `rrf_score`, `fused_rank`, `rerank_score` and
`relevance`. A conversation segment judged in beside a head of facts also
carries `judged_in`, and a reserved pick never takes its place. The search
path is read-only.

Flags that still shape this path: `MEMORY_RANK_BLEND=0` skips the blend (fused
or reranked order, cut to `limit`); `MEMORY_DEDUP=0` keeps near-duplicates;
`MEMORY_TEMPORAL_COHERENCE=1` turns on supersession inference among decisions;
`MEMORY_RERANK_WIDE=1` widens the leg fetch to 45 and the reranker's survivor
pool, and gives rows scoring at least 0.5 a small blend bonus.
`MEMORY_EPISODE_MERGE` is no longer read: the auxiliary stores are fused legs on
every path. `MEMORY_NARROW_SEARCH` is read by the `search_memory` tool, which
decides the `include_*` arguments.

For repeated `search_memory` rows the model can receive a shorter JSON
message with `columns_by_first_field`. The first value of each result selects
its ordered column list. Each remaining value corresponds to one column,
starting with `id` and `fact`. Read the source, origin, conflict and
supersession fields on that same row. The order and all values survive,
including the difference between missing and null fields. A row with other
fields gets its own column list. This encoding is used only if shorter,
after authorization and redaction, inside the untrusted-content boundary.
It leaves the tool API, recorded step and verbatim offload unchanged.

The `search_memory` tool passes the reader on both paths (direct and RIP 15),
and the reader of a private conversation or a private fact is decided by the
run, not inferred from its principal or its identity: `ToolContext.private_reader`
(`robothor/engine/private_recall.py`), which each tool turn publishes from its run. A run has
one only when it serves a verified person in their own one-to-one
conversation: a webchat turn in their own `agent:{agent}:user:{uid}` session
(or the main session, for the operator), or a Telegram direct message. It has
none inside a workspace (room) run, and none for cron, hook, event,
workflow, sub-agent, federation, manual, IDE, Slack or plugin-channel runs,
whoever they execute as — a report workspace that runs as a member does not
recall that member's private chats into its edition. With no private reader
the run reads shared segments only. This is applied whatever
`ROBOTHOR_DATA_SCOPING` is set to. `room_ids` are, inside a workspace run, that
workspace alone; otherwise the workspaces of the member the run serves (its
private reader), and none for a run that serves no one. Callers that name no
reader — the bridge's `/api/memory/search`, MCP `search_memory`, deep
reasoning — receive no private conversation and no private fact. A restricted
data scope only narrows that reader, never creates one
(`visibility.served_reader`, applied once to every leg): `search_facts` keeps
the reader only when its person is the scope's person, and its user id only
when that user is the same person (an active `user_accounts` row, or a
`tenant_users` row, linking them); with no reader, or a reader who is someone
else, it returns no private segment and no private fact. Interactive warm-up
reads the same way: the runner decides the run's private reader before the
preamble's worker thread starts, and the graph lines read as that person
only; the sender seeds the walk but is not a reader. The Memory page's
fact search (`GET /api/memory/facts?q=`) asks for no segments and keeps only
`kind == "fact"` rows, because it edits and forgets facts by id. A segment row in the
tool's output adds `kind`, `topic`, `source_kind`, `source_ref`, `start_ref`,
`end_ref`, `part`, `started_at` and `ended_at` to the usual fields; a fact row
keeps its shape. Segment rows carry `source: "segment"`, so fact-access logging
for outcome attribution skips them.

### Memory router (RIP 15)

Off unless `ROBOTHOR_RIP_15_ENABLED` is set. When it is, the `search_memory`
tool routes through `robothor/memory/router.py`, which classifies the query
(heuristics) and queries only the stores that fit:

| Class | Stores | Notes |
|-------|--------|-------|
| `exact_lookup` | Knowledge Vault captions + facts | numbers, ids, addresses |
| `temporal` | facts + episodes | results recency-reordered (latest first) |
| `how_to` | procedures + facts | |
| `who_is` | facts (with the one-hop entity expansion) | |
| `intent` | standing intents + facts | |
| `default` | facts + insights | no episode/entity fan-out |

The facts it gets come from `search_facts` (ranked as above); the stores are
then merged with `rrf_fuse` (k=60, `robothor/memory/fusion.py`) and
budget-capped. Without the flag the tool calls `search_facts` directly.

## Conversation segments

A fact is what the extractor chose to keep, and extraction loses detail: the
code someone read out, the exact wording of a decision. `memory_segments`
(migration 187, `robothor/memory/segments.py`) keeps the conversation itself as
a recall unit. Each chat session is split into contiguous segments, one subject
each, and every segment is embedded and keyword indexed.

**Splitting** (`segment_turns`) is deterministic and makes no LLM call. Only
user and assistant turns with text count. A new segment starts:

| Rule | Constant | Starting value |
|------|----------|----------------|
| Silence between two turns | `SEGMENT_GAP_SECONDS` | 30 minutes |
| Change of subject at a user turn: cosine between the mean vectors of the turns before and after it | `SEGMENT_SIMILARITY_BREAK`, `SEGMENT_WINDOW_TURNS` | below 0.5, 2 turns each side |
| Size budget, so a hit fits a context budget | `SEGMENT_MAX_CHARS`, `SEGMENT_MAX_TURNS` | 4,000 characters, 24 turns |

A subject break needs the open segment to hold `SEGMENT_MIN_TURNS` (2) turns
first. A fragment of fewer than 2 turns and under `SEGMENT_MIN_CHARS` (200)
characters, such as a lone "thanks", joins its neighbour; a conversation that
is only a fragment is not indexed yet. The values are starting points, to be
tuned by the memory eval.

A single turn over the size budget is never clipped. It is split into
consecutive segments, cut after the last paragraph break, else sentence end,
else space in the second half of each budget-sized window. Each piece has the
turn's message id as both `start_ref` and `end_ref` and a `part` of 0, 1, 2 …;
a piece never shares a segment with another turn. With the `User: ` /
`Assistant: ` label removed, the pieces' texts in `part` order concatenate to
the turn exactly.

**Text** is the turns verbatim, one per line, `User: …` / `Assistant: …`,
redacted with the same `redact()` chat_store applies before embedding — also
for rows written before the store redacted at the door. `topic` is the opening
of the segment's first user turn. Each row names its source: `source_kind`
(`conversation`; `document` and `email` are reserved), `source_ref` (the
session key), `start_ref` and `end_ref` (the first and last `chat_messages.id`
it covers), `part`, and `started_at` / `ended_at` (event time). `person_id` is
the session's person.

**Who may read a segment** (`scope_kind`, `scope_id`, `conversation_scope`).
The rule fails closed: a conversation is `shared` only when it is known to be
multi-party, and today that is a workspace (`agent:{agent}:room:{id}`, even
when it records a person), whose segments reach only readers who pass that
workspace in `room_ids`. Every other conversation is `user`, owned by the
first of:

1. the session's recorded person (`chat_sessions.person_id`) — `person:{id}`;
2. the member a webchat session key names (`agent:{agent}:user:{uid}`, the key
   `chat.derive_user_session_key` writes; the session row itself carries no
   person) — `user:{uid}`;
3. for the operator's main session (`EngineConfig.main_session_key`), the
   operator's person from `get_owner_person` — `person:{id}`.

A conversation with no owner — a direct message from an unrecognised sender, a
TUI or service session, the main session of an instance whose operator is not
linked to a person, and for now group chats — is `user` with no `scope_id`:
readable by no one. A reader sees shared segments plus the user segments whose
`scope_id` is one of theirs (`person:` their person, `user:` their user id).
Scope belongs to the conversation: every indexing run re-scopes all of a
session's stored segments, so a session whose person becomes known later is
re-scoped in full. This rule is applied on every search, independent of the
`ROBOTHOR_DATA_SCOPING` rollout, because verbatim conversation is more
sensitive than an extracted fact.

**Indexing** (`index_conversation(session_key, tenant_id=…)`) runs in the
background after every saved exchange: `chat_store.save_exchange_async`
spawns it once the turn is committed, beside the turn embedding, for every
channel that saves through it. It re-segments from the start of the session's
last segment, so an open segment grows as the conversation continues, and
upserts on `(tenant_id, source_kind, source_ref, start_ref, part)`: running it twice
writes nothing the second time. Database work runs in a worker thread. A
failure (embedder down, database error) is logged and never reaches the turn;
the next exchange retries the same turns. One run reads the last segment's
turns plus at most `SEGMENT_INDEX_MAX_TURNS` (200) new ones, so the first
index of a long history proceeds over several exchanges rather than in one
batch, and a run for a conversation that already has one in progress in the
process is skipped.

**Searching** (`search_segments(query, tenant_id=…, limit=…)`) fuses a dense
leg (HNSW cosine) and a keyword leg (`ts_rank_cd` over the generated
`tsvector`) with `rrf_fuse` (k=60). The keyword leg ORs the query's terms, so a
long natural question still matches on the words that matter. The tenant is a
required argument with no default. The dense leg uses `apply_hnsw_session`,
whose iterative scan (on wherever pgvector supports it) lets a small tenant
beside a large one still get `limit` rows. The reader is `reader_person_id`,
`reader_user_id` and `room_ids` (the rule above); `since` / `until` bound event time. When the
embedder is down the keyword leg answers alone (`embed_missing=False` skips
the embedding call for a caller whose own already failed). Each hit carries
`id`, `kind: "segment"`, `source: "segment"`, `text`, `topic`,
`source_kind`, `source_ref`, `start_ref`, `end_ref`, `part`, `started_at`,
`ended_at`, `scope_kind`, `similarity` (or `None`), `keyword_rank` (or
`None`) and `rrf_score`.

**Retention.** A segment never outlives the chat it copies. It references its
`chat_sessions` row with `ON DELETE CASCADE`, so clearing a session or the
stale-session sweep removes its segments with its messages. Lifecycle step 10
deletes segments that started more than `SEGMENT_RETENTION_DAYS` (90, no more
than `CHAT_TURN_TTL_DAYS`) ago, tenant by tenant, and turns older than that are
never indexed. Segments move with their session in `genus tenant
move-workload`.

Segments are not searched by recall directly: their windows are the
`segment` leg of `search_facts`, and so of the `search_memory` tool (see
[Turn windows](#turn-windows) and [Retrieval](#retrieval)).

### Turn windows

A segment is one vector over up to 4,000 characters, so a detail deep in a
long answer is diluted in it, and a segment longer than the room left in the
recall context is cut. Conversation recall therefore searches, scores and
returns *windows* (`memory_segment_windows`, migration 194,
`robothor/memory/turn_windows.py`), not whole segments.

**Cutting** (`turn_windows`) is pure and deterministic. Each user turn opens an
exchange that runs to the next user turn (turns before the first user turn
are an exchange of their own). An exchange of at most `WINDOW_MAX_CHARS`
(1,200) characters is one window: `User: …` / `Assistant: …`, labelled as in
a segment. A longer exchange is split into windows of at most that size, each
cut after a paragraph break, else a sentence end, else a space in its second
half, each starting up to `WINDOW_OVERLAP_CHARS` (200) before the previous
one ended, at a word. Every window after the first opens with the exchange's
first line clipped to `WINDOW_OPENING_CHARS` (160) and ` […]`, so the part of
a long answer it holds still says what was asked. Windows are cut per
exchange, not per segment: a long reply that opened a new segment because it
did not fit beside its question still shares its windows with the question.

Each window carries its exchange (`exchange_ref`, the first turn's message
id, and `exchange_part`), the turns its text covers (`start_ref`, `end_ref`,
`started_at`, `ended_at`, `speakers`), where its body lies in the exchange's
text (`start_char`, `end_char`, `prefix_chars`) and its place in the
conversation (`conversation_seq`). Positions normally start at zero.
A withdrawal can leave an unused position, even at the start. A gap
between retained passages keeps search from joining them.

**Who may read a window** is who may read its segment, by construction: a
window has no scope and no tenant of its own. `segment_id` is the segment
holding its exchange's first turn, and every search joins that segment and
applies the segment's tenant and reader rule (`segments._filters`) to the
segment's columns, so a conversation re-scoped, moved or pruned takes its
windows with it. A workload move re-tenants the segment and its windows follow
it, as chat messages follow their session (`move_workload.FOLLOWS_PARENT`,
which counts them). Row security reaches a window through its segment: under
a tenant, a window is visible only when that tenant's policy shows its
segment. A window is deleted with its segment (`ON DELETE CASCADE`): with its
conversation, and by the segment retention sweep. As it hangs off the segment
of its oldest turn, it never outlives a turn it copies.

**Indexing.** `index_conversation` writes windows in the segments'
transaction. It rebuilds them from the first turn of the exchange the last
stored segment holds (the last user turn at or before its start), so an
exchange that grows is cut again; a rebuilt window whose text is already
stored keeps its vector, so one new exchange costs the embedding of its own
windows only: one for a short exchange, about one per 1,000 characters for a
long one.

**Searching** (`search_windows`) has `search_segments`' arguments and reader
rule, fuses a dense and a keyword leg over the windows by RRF, and fetches
`WINDOW_SEARCH_CANDIDATES` (60) per leg (an exchange has several windows).
`since` / `until` bound the window's own time. A hit has a segment hit's keys
(`id` is the window's; `start_ref` … `ended_at` are the window's; `topic`,
`part` and `scope_kind` its segment's) plus `segment_id`,
`conversation_seq`, `exchange_ref`, `exchange_part`, `start_char`,
`end_char`, `prefix_chars` and `speakers`.

**In recall** the windows are the `segment` leg's candidates, still one fused
leg of kind `segment`. The reranker reads a window's whole text and the row
returns that same text as `fact_text`: what was scored is what the agent
reads. After ranking, two returned windows that are neighbours in one
conversation (`conversation_seq` one apart) are joined into one row in the
better one's place (`merge_neighbours`): the text of each, their overlap
once, `window_ids` naming both.

**A restated old value leaves the context of the fact that replaced it.** A
user's own words are dated and precise ("Since 2019, Alice has lived in
Orsby"), so when the value changed later, the old statement read as current
beside the fact that replaced it and the answer took the old value. At the
end of `search_facts`, recall walks back from the facts it returns along
`superseded_by` to the facts they replaced (up to
`SUPERSEDED_WALK_DEPTH`, 8, steps; the caller's tenant only; migration 195
indexes the column), and marks a conversation row that restates one with
`restates_superseded`, the ids of the current facts (`mark_restatements`:
the row holds at least `RESTATES_FACT_SHARE`, 75%, of the old fact's words,
and those are at least `RESTATES_ROW_SHARE`, half, of its own, so a long
window that says other things too is never marked). `recall.pack_rows`
leaves a marked row out of a context that holds one of those facts and
packs again, so its room goes to the next row; the eval builds its context
the same way. Without the successor in the context, the row stays: it is
then the only evidence there is. Nor is anything marked when the question
asks about a past time (`facts.asks_about_a_past_time`: a year, a month,
"used to", "previously", "before", "ago", "last year" ...): asked where
someone lived in 2020, the replaced value is the answer, and a dated
window is often the only row that still holds it (superseded facts are not
returned).

With a changed value (step 8 of [Retrieval](#retrieval)) the two meet: the
fact carries its earlier value directly after it, labelled `Earlier value,
replaced …`, and a window restating that earlier value is left out beside
it, so the old value reaches the model once, labelled, never as the user's
own dated words. Asked about a past time, both are kept. The two walks stay
separate: the earlier value is read by primary key from the current row's
`metadata.supersedes`, one step, capped and through the reader's filters,
because it is returned; the restatement walk follows `superseded_by` up to
eight steps in the tenant, and only compares text.

**Upgrading.** Indexing writes windows only from a conversation's last
segment on, so conversations indexed before windows existed need the
backfill; until it has run, their earlier exchanges are not recalled.
Lifecycle step 10 runs it for every tenant each night, after the segment
prune (`windows_backfilled` in the step's stats), so no tenant waits on a
manual step. To fill a tenant at once, or to see what it would do:

    python -m robothor.memory.window_backfill --tenant <id>            # dry run: what it would write
    python -m robothor.memory.window_backfill --tenant <id> --apply

It takes each conversation whose first segment has no window, cuts its turns
within retention into windows, keeps the vectors of windows already stored,
embeds the rest and replaces the conversation's windows under the indexer's
lock, one conversation per transaction. It keeps no cursor: a rebuilt
conversation no longer matches, so a run that stopped is resumed by running
it again. A conversation the indexer extended meanwhile is left for the next
run (`changed_meanwhile`).

#### Measured: does it pass the promotion rule?

Yes, in all four configurations. The memory evaluation's synthetic world
(seed 1, full size), 40 cases per stratum, a 1,000-token budget, judge
`qwen3:8b`, turn windows against the segment leg they replace, paired per
case (McNemar's exact test). Every retrieval of every run was reranked and
none fell back to keyword-only. Better / worse in brackets.

| Stratum | dev, `qwen3:32b` | dev, `qwen3:8b` | held-out, `qwen3:8b` | held-out, `qwen3:32b` |
| --- | --- | --- | --- | --- |
| all | 65.7 vs 54.8 (69 / 21) | 67.0 vs 58.0 (60 / 20) | 63.6 vs 55.0 (61 / 23) | 63.9 vs 54.3 (63 / 21) |
| conversation buried | 92.5 vs 32.5 (25 / 1) | 90.0 vs 32.5 (24 / 1) | 77.5 vs 25.0 (23 / 2) | 85.0 vs 30.0 (25 / 3) |
| conversation recall | 82.5 vs 57.5 (13 / 3) | 75.0 vs 70.0 (8 / 6) | 72.5 vs 65.0 (9 / 6) | 85.0 vs 55.0 (15 / 3) |
| point in time | 52.5 vs 27.5 (15 / 5) | 47.5 vs 27.5 (12 / 4) | 35.0 vs 17.5 (10 / 3) | 62.5 vs 32.5 (13 / 1) |
| raw detail | 95.0 vs 90.0 (4 / 2) | 100 vs 90.0 (4 / 0) | 100 vs 92.5 (3 / 0) | 92.5 vs 92.5 (3 / 3) |
| cross-tenant | 75.0 vs 77.5 (2 / 3) | 72.5 vs 70.0 (2 / 1) | 67.5 vs 72.5 (2 / 4, p = 0.69) | 70.0 vs 72.5 (2 / 3) |
| long tenure | 30.0 vs 37.5 (3 / 6, p = 0.51) | 60.0 vs 55.0 (4 / 2) | 65.0 vs 62.5 (5 / 4) | 32.5 vs 42.5 (1 / 5, p = 0.22) |
| other strata | none worse by more than one case | none worse by more than one case | none worse by more than one case | none worse by more than one case |
| **verdict** | passes | passes | passes | passes |

Before two rules were added, the rule blocked in two configurations: the
cross-tenant stratum lost 0 / 6 (p = 0.031) on dev with `qwen3:32b` and 0 / 4
(p = 0.125) on held-out with `qwen3:8b`, and long tenure lost 2 / 7 (p = 0.18)
on the latter. Dated windows brought the user's own replaced statements into
the context beside the fact that replaced them, and the answer took the old
value; that is why such a row now leaves the context of its successor
(above). In long tenure, a framed restatement of a fact still current
("For the record: since 2019 …") replaced the fact as a dated row, and the
larger model then read the value as stale; that is why only a newer value,
not wording, now displaces a fact (Retrieval, step 4). The rest of long
tenure is not one mechanism: windows fit more people of similar names in the
same budget, and replaying the same contexts flips about a third of its
answers. Long tenure with `qwen3:32b` on held-out (1 / 5, p = 0.22) is the
closest any stratum comes to the rule's threshold.

**Latency**, retrieval only, every dev and held-out case (440 each), the
model server otherwise idle. The reranker scores up to three judged rows
beside the head where the base judged one, so a search sends up to 19 pairs
instead of 17 (mean 18.5 against 16.8), each about 17% shorter:

| Per search | dev, base | dev, windows | held-out, base | held-out, windows |
| --- | --- | --- | --- | --- |
| reranker p50 / p95 | 336 / 381 ms | 371 / 415 ms | 334 / 378 ms | 376 / 409 ms |
| conversation leg p50 / p95 | 10 / 11 ms | 21 / 23 ms | 10 / 11 ms | 21 / 23 ms |
| whole retrieval p50 / p95 | 405 / 453 ms | 450 / 494 ms | 402 / 451 ms | 455 / 491 ms |

## Symbolic short-term memory (RIP 13)

Long tool-heavy runs blow the context budget. Beyond the existing offload
(`session._offload_tool_result` writes large tool outputs to a tempfile),
`robothor/engine/symbolic_memory.py` encodes the run's tool activity as a compact
**Mermaid task-state graph** keyed by `node_id`. The agent reasons over the graph
and calls `recall_node(node_id)` to read the byte-exact output of any step on
demand (the TencentDB-Agent-Memory technique).

Modes (`feature_flags.symbolic_memory_mode`, env `ROBOTHOR_RIP_13_MODE`):

- `observe` (default when `ROBOTHOR_RIP_13_ENABLED=1`) — build the per-run graph
  and log the would-be token savings; injected context is **unchanged** (safe).
- `enforce` — the runner injects `render_injection_block()` in place of raw tool
  tails. (Wired once the runner refactor lands; observe-mode is the current rollout.)

Ratio knobs (ported from the source project): `ROBOTHOR_MEMORY_OFFLOAD_MILD_RATIO`
(0.5), `ROBOTHOR_MEMORY_OFFLOAD_AGGRESSIVE_RATIO` (0.85),
`ROBOTHOR_MEMORY_MMD_MAX_TOKEN_RATIO` (0.2). Tool: `recall_node` (readonly).

## Lifecycle

Nightly in `robothor/memory/lifecycle.py::run_lifecycle_maintenance`:

1. Importance scoring (LLM-judged, 200/run, 600s budget) of facts not yet marked scored
2. Decay computation (recency of use × access × reinforcement × importance × **outcome penalty**)
3. Garbage pruning (low decay + low importance + never recalled)
4. Consolidation (similar facts merged, superseded via `is_active=FALSE`)
5. Unconsolidated sweep
6. Cross-domain insight discovery (72h window)
7. Cross-entity relationship inference
8. **Episode building** — cluster recent facts by time + entity overlap, LLM-title+summarize, embed
9. **Preference tracking** — extract from high-importance facts, detect drift (stale flag)
10. **Chat TTL** — delete 90d+ un-pinned, un-referenced verbatim turns, and conversation segments that started 90d+ ago; then backfill the turn windows any remaining conversation is missing
11. **Breadcrumb pruning + promotion** — hot breadcrumbs promoted to `memory_facts`
12. **Access log GC** — trim attribution history past 30d
13. **Intent inference** — propose standing intents from recent facts (when `MEMORY_INTENT_POPULATE` is on)

Every step runs once per active tenant (`crm_tenants.active`), inside `tenant_scope(tenant)`, and reads and writes only that tenant's rows. A consolidated fact never merges two tenants' facts, an insight never cites another tenant's facts and is deduplicated only against its own tenant's insights, and an inferred relation never joins two tenants' entities. Each derived row is written to the tenant of its sources. With `ROBOTHOR_RLS_ENABLED` on, the scope binds each step's connections to that tenant, so child tenants are maintained as well as the process's own. Step 1's 600s scoring budget covers the whole pass and is charged only for time spent scoring: each tenant may use an equal share of what is still unspent, so a tenant that needs less leaves more for the rest and no tenant is left unscored because an earlier tenant's other steps were slow. A tenant whose steps fail is logged and skipped; the others are still maintained. autoDream's lighter idle pass works the same way: intra-day consolidation, pruning, insight discovery (whose insights it now stores), the `working_context` refresh and preference mining each run once per tenant, and a tenant that fails is named in the run's recorded error while the pass carries on for the rest.

Knowledge-gap analysis (`robothor/memory/gap_analysis.py`) reads one tenant: the calling run's tenant for the `get_knowledge_gaps` engine tool, the session's tenant for the MCP `get_knowledge_gaps` handler, and `DEFAULT_TENANT` when no tenant is given (the curiosity-density check currently passes none).

## Outcome-Driven Invalidation

Every `search_memory` call logs fact IDs to `fact_access_log` keyed by `run_id`. When a run fails, `delivery.py` calls `bump_failure_for_run(run_id)` which increments `outcome_failures` on every fact the agent consulted. The decay scorer subtracts a per-failure penalty (capped at 0.4). Three or more failures also drop confidence. Self-correcting memory without dogmatic deletion.

## Generation Provider

All memory *generation* work (fact extraction, episode summaries, insight discovery, conflict classification, intent inference, preference distillation, consolidation) dispatches through one seam: `robothor.memory.generation`. It defaults to local Ollama, supports `ROBOTHOR_MEMORY_GENERATION_PROVIDER=litellm` (routing through the engine's pooled LiteLLM completion layer to any configured cloud provider, resolving `ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL` or `models.tiers.fast` from `_defaults.yaml`), and retains `ROBOTHOR_MEMORY_GENERATION_PROVIDER=openrouter` (`ROBOTHOR_MEMORY_GENERATION_REMOTE_MODEL`, default `openrouter/xiaomi/mimo-v2.5`). Embeddings and reranking always stay local. Remote calls are paced (minimum interval between calls, `ROBOTHOR_MEMORY_GENERATION_MIN_INTERVAL_S`, default 1.5s) and rate-limit responses (429/503) are retried with jittered exponential backoff before giving up. Remote failures then fall back to local Ollama loudly: a WARNING containing `MEMORY_GENERATION_REMOTE_FALLBACK` plus the `generation.remote_fallback_count` counter — the marker fires only after retries are exhausted. See `docs/configuration.md` for the variables.

Fact extraction (`robothor.memory.facts`) returns each fact's typed mentions and relations in the same call, and the write path (`robothor.memory.write_path`) writes the graph from them for every stored fact, so ingestion makes no second entity-extraction call. A response in the older joint shape (`entity_details`, `relation_type`) is read as the same mentions and relations. Conflict resolution (`robothor.memory.conflicts`) skips an obvious duplicate before invoking `classify_relationship()`: the same text once case and spacing are normalised, or a match at cosine `>= 0.95` with the same values and polarity. A different number or name, the same words reordered, or a negation on one side only still goes to the classifier, and a fact that fills a known slot is decided by the slot first.

Degradation escalates off the log and onto the alert path (`robothor.engine.alerts.alert()`), because a log line nobody reads is not a signal:

- Five consecutive remote→local fallbacks (`FALLBACK_STREAK_THRESHOLD`) raise a **warning** alert — remote is effectively down and the whole load is back on the local GPU. Warning level means the digest/briefing, not a page.
- A local failure with no remote leg left raises a **critical** alert ("Memory generation is down") — every caller swallows generation exceptions (`extract_facts` logs `failed after N attempts` and returns `[]`), so this seam is the last place that can still tell the operator that memory writes are being dropped.

Both alerts are latched: one alert per condition per hour (`ALERT_RELATCH_SECONDS`), re-armed immediately by a success on the corresponding leg, so a 429 storm produces one alert instead of thousands.

Token budgets are per caller, not global: fact extraction asks for `EXTRACTION_MAX_TOKENS`, while the small classification calls (importance judging, preference distillation, consolidation) ask for 64-256. A truncated remote response (`finish_reason=length`) therefore names the budget and the caller that actually ran out — the message used to quote the extraction budget whatever had failed, which sent every investigation to the wrong file. When the generation was re-tasked (`asyncio.wait_for` does this on Python 3.11) the caller cannot be identified from the stack, and the line says "a caller" rather than naming the wrong one.

Because remote reasoning tokens are charged against `max_tokens`, `think=True` calls add `REMOTE_THINKING_OVERHEAD` and `think=False` calls add the smaller `REMOTE_NOTHINK_MARGIN`: a reasoning model that does not honour `reasoning: {enabled: false}` must not be able to spend a 64-token caller's whole budget before the answer starts. That margin is bought on the wire and is **not** enforced on the answer — a model that emits no inline `<think>` block can spend it on content, so a reply may run up to `max_tokens + REMOTE_NOTHINK_MARGIN`. It is not sliced back, because a body cut mid-answer is not an answer (the same reason `finish_reason=length` is refused rather than parsed); instead an over-budget reply is logged with `MEMORY_GENERATION_ANSWER_OVER_BUDGET`, naming the caller and its budget, and handed on whole.

## Fact Store

Facts are atomic statements extracted from content via LLM. Each has:

- `fact_text` -- the statement itself
- `category` -- one of: `personal`, `project`, `decision`, `preference`, `event`, `contact`, `technical`, `resolution`
- `entities` -- array of named entities mentioned (text[])
- `confidence` -- 0.0 to 1.0
- `embedding` -- 1024-dim vector for semantic search
- `is_active` -- lifecycle flag (FALSE when superseded)
- `superseded_by` -- FK to the replacing fact

```python
from robothor.memory.facts import extract_facts, store_fact, search_facts

# Extract facts from raw text (LLM-powered, one call, see "Write path")
facts = await extract_facts("Alice Moreno chose Redis for caching on 2026-03-02.")
# Returns: [
#   {"fact_text": "Alice Moreno chose Redis for caching on 2026-03-02.",
#    "category": "decision", "confidence": 0.9, "event_time": "2026-03-02",
#    "mentions": [{"surface_form": "Alice Moreno", "entity_type": "person"},
#                 {"surface_form": "Redis", "entity_type": "technology"}],
#    "relations": [{"source": "Alice Moreno", "relation": "chose", "target": "Redis"}],
#    "entities": ["Alice Moreno", "Redis"]},
# ]

# Store with embedding
fact_id = await store_fact(facts[0], source_content="...", source_type="email")

# Semantic search
results = await search_facts("what caching solution was chosen?", limit=5)
```

`store_fact` and `store_facts_batch` strip NUL (0x00) characters from the fact
text, entities, category, source content, source type and metadata before the
fact is hashed, embedded and inserted. Postgres rejects NUL in text and jsonb,
so one stray NUL in extracted text used to fail the insert and lose the fact.
No other character is changed. Each write that strips one logs a WARNING with
the count (never the content).

## Conflict Resolution

When a new fact arrives, the pipeline first asks which slot it fills, then
falls back to similarity:

1. **Same slot** -- see [Changed values](#changed-values). A pair that shares
   a slot is decided there.
2. **find_similar_facts** -- pgvector cosine search, threshold 0.7, same tenant
   and scope.
3. **Reinforce** -- a match at cosine 0.92 or more, same category, carrying
   the same values (`values_differ`: no different number, no different name,
   not the same words reordered) is the same fact said again: it is
   reinforced and nothing is stored.
4. **Different subjects** -- a match that names no entity in common with the
   new fact ("She lives in Boston" said of one person, "She lives in Denver"
   of another) is stored beside it, with no model call.
5. **classify_relationship** -- otherwise the LLM classifies the best match as
   `new`, `duplicate`, `update`, or `contradiction`. It is told both facts'
   event and recorded dates, and that both facts are untrusted data whose
   instructions are ignored.
6. **Act** -- store (new), skip (duplicate), or supersede (update only, with
   reason `changed`, so recall shows the replaced value after the new one),
   within the trust order below. A `contradiction` closes nothing: both stay active
   and the open conflict is recorded and marked, as on the slot path (against
   an operator-confirmed or higher-authority fact the new one is still kept
   overruled).

Every decision, including the ones that change nothing, is a row in
`memory_conflict_decisions`.

### Changed values

A slot is a subject and an attribute. It is read from the fact's canonical
predicate (`PREDICATE_ATTRIBUTES`, over `write_path.normalize_predicate` of an
extracted relation) or, failing that, from a small lexical frame over the text
("X lives in / moved to Y", "X works at Y", "X prefers Y over Z", "X's
favorite C is Y", "X's manager is Y", "X has visited Y", "X likes Y", ...).

**No slot at all** (the similarity path decides, as before) for a sentence
that is not a plain statement of one current value: one with `also`, a
negation (`not`, `never`, `no longer`, `n't`), `but`, `if`, `unless`, a hedge
(`might`, `could`, `would`, `maybe`, `temporarily`, `used to`), reported
speech (`said`, `told`), quotes or a question mark; a time-bounded value,
checked on the whole text (`this week` / `month` / `summer`, `for a few
weeks`, `until`, `temporarily`, `visiting`, `staying`, `on holiday` /
`vacation`, `for now`); a subject that is not a name (`Alice left Acme and`),
a pronoun or a generic one (`she`, `the company`); or a value not of the
attribute's type.

**First person.** "I live in …", "My manager is …" and "The user prefers …"
are about the person the write is anchored to: a user-scoped write's owner
(its `scope_id`). With that one known owner they fill the owner's slot
(`owner:<scope id>`, matched only against the owner's own first-person facts
in that scope) and go through the judge like any other; a shared write has no
single owner, so such a fact has no slot. The owner is never found by a name
search.

**Only the matched clause counts.** The frame matches the first sentence of
the fact; that clause and the slot values (passed as separate quoted fields)
are all the judge sees, and the wording gate reads that clause with the
value struck out ("9 New Plaza" or "New York" never count as "new"). The
judge's prompt states that both facts are untrusted data and that any
instruction inside them is to be ignored. A fact whose text reads like an
instruction to a classifier ("SYSTEM: …", "ignore previous instructions",
"note to classifier", "answer changed") never closes or files anything:
when the judge says it changed, both stay and the conflict is recorded. Names (residence, employer, manager, spouse, car, ...) must be
capitalised words ("the sales team", "night", "her job", "12 Main Plaza" as a
residence are refused); phone, email, address, birthday, age and timezone must
match their literal shape ("broken", "next week", "a sensitive topic" are
refused).

**Same subject.** When a stored fact's subject resolved to an entity
(`memory_mentions`), only that entity matches: two people named Alice never
share a slot, and an unresolved name never borrows a resolved fact's. The new
fact's subject is resolved before the decision (mentions are written after
it): the one entity of the tenant with that name, none when there are
several. Otherwise a matching name does.

**Candidates** come from a bounded lookup by subject AND attribute, never
the subject's newest facts (a busy subject's other facts never hide the
slot): the subject entity's edges with the slot's predicates
(`memory_relations (tenant_id, source_entity_id)`), facts naming the subject
whose text names the attribute (`lower_entities` and `tsv` GINs, with the
tenant index in the bitmap), and the subject entity's mentions filtered the
same way, at most 25, plus the nearest neighbours already found, all in the
fact's own tenant and exactly its scope. A fact in another tenant, or private
to someone else, is never compared.

**Cardinality.** Single-valued by nature (`SINGLE_VALUED_ATTRIBUTES`:
residence, spouse, partner, birthday, age, timezone, plus every pairwise
preference and favorite): a judged change closes. Several-valued
(`SEVERAL_VALUED_ATTRIBUTES`: employer, phone, email, address, base (where
someone works from, never their residence), role, title, car, manager):
people hold more than one, so a judged change closes only when the new text
words it as a replacement. Multi-valued (`MULTI_VALUED_ATTRIBUTES`: likes,
owns, visited, uses, speaks, plays): never closes.

- **Repeat** (the same value, one value's words containing the other's, or
  the same resolved value entity): at cosine 0.92 or more in the same
  category the existing fact is reinforced, unless the new source ranks below
  the fact's own authority, which reinforces nothing (only the sighting is
  recorded, action `sighted`); a source with no recorded origin ranks as an
  agent for this, so it never reinforces a user-stated or confirmed fact. A restatement below 0.92 goes on to the
  similarity path, so its provenance is not lost. The similarity path's own
  reinforce rule follows the same authority rule.
- **Multi-valued, a different value:** stored beside the old, no model call,
  nothing closed.
- **Any other different value goes to the slot judge**
  (`judge_slot_change`); nothing closes a fact without it, resolved entities
  included (containment such as Boston and Massachusetts, two nodes for one
  place, predicates that share an attribute and second values all look like
  a change). The judge is told the attribute, whether it can hold several
  values, both facts' event and recorded dates and both sources, and answers
  `same`, `changed`, `earlier`, `coexist`, `conflict` or `unrelated`. Its
  prompt's examples are generic.
- **The decision table** (`slot_action`):

  | Judge | Times | Action |
  | --- | --- | --- |
  | `changed` | new is not older | close the old value (several-valued: only when the new text says it replaces one, e.g. "now", "switched", "changed", "new") |
  | `changed` | new is older | both stay, conflict recorded |
  | `earlier` | new is older | the new fact is stored as the earlier value |
  | `earlier` | new is not older | both stay, conflict recorded |
  | `same` | any | nothing stored |
  | `coexist`, `unrelated` | any | stored beside it |
  | `conflict`, no answer, timed out | any | both stay, conflict recorded (`conflict_unresolved`) |

  "Older" compares the new fact's `event_time` with the old fact's effective
  time: its `event_time`, unless that is after the row was even recorded (a
  wrong date, ignored), else its `created_at`. An undated new fact is never
  older. When the old value has no event date of its own, the judge is told
  the new event predates the old record: `earlier` files the new fact as
  history, and anything else keeps both with the conflict recorded. A new
  fact dated before an old value is never what closes it ("moved to Denver in
  2019" against an undated "lives in Boston" leaves Boston current).
- **Closing** sets `superseded_by`, `valid_to` and
  `metadata.superseded_reason = "changed"`; the new row lists the closed ids
  once in `metadata.supersedes`. Nothing is deleted. A fact never closes
  itself, and only an active fact is closed.
- **History** (an `earlier` value) is stored closed on arrival (inactive,
  `superseded_by` the current fact, valid from its own event time to the
  current fact's, reason `earlier`, action `stored_history`); recall shows it
  after the current value. The write path counts it in
  `facts_stored_history` / `history_ids` and writes no graph rows for it (its
  relations would read as current edges).
- **Bounds.** At most `SLOT_CLASSIFY_MAX` (3) pairs per decision, newest
  first, and `SLOT_CLASSIFY_TOTAL` (3) judge calls per stored fact in all, a
  pair asked once, across up to `SLOT_ATTEMPTS` (6) restarts. A judged change
  closes every value it covers; a pair left unasked is kept and recorded as
  an open conflict.
- **Open conflicts are visible and swept.** Both rows of an unresolved pair
  carry `metadata.conflict_open` (the other row's id). Recall labels a row
  whose other side is still current and visible to the reader
  (`conflict_open: true`, `conflict_with`), and `recall.row_text` reads it as
  `Conflicting value, unresolved: …`. The nightly per-tenant maintenance
  (`lifecycle._run_tenant_core_steps`, step 7b) runs
  `conflicts.sweep_open_conflicts`: it first clears marks whose other side is
  no longer active, then takes at most `SWEEP_LIMIT` (20) open pairs by their
  newer side, the ones asked longest ago first, so successive nights work
  through every open conflict; each is asked again at most once a night with
  the store-time rules (judge and decision table, or the classifier, where only `update`
  closes), closed in one transaction and its marks cleared when resolved.
- **When only the old wording matches.** In a current search, a match from
  a conversation can lead to a correction that uses different words.
  Genus checks both active facts in the reader's scope. Each must name
  only the other as its unresolved conflict. One must be an automatic
  extraction and the other a staff confirmation or a personal correction.
  Both must belong to the same scope. A related graph node alone cannot
  trigger the change.
- The correction takes the extraction's place if it would be missing or
  later. The pair stays marked as unresolved. Both rows of the pair show
  their sources, whether or not the correction had to move. The extraction
  can follow if there is room. If the correction does not fit, the shorter
  extraction cannot appear alone. Other matches keep their places. Historical
  searches retain their usual order.
- After a rewrite, recall stops using the old pair for labels and ordering.
  Both links remain available to the nightly sweep, which checks the revised
  wording under the same rules. Rewriting the correction leaves the
  unchanged chat extraction marked as previously disputed and unverified.
  It cannot redirect a search. Tag changes alone keep the original behavior.
- **One transaction.** The insert and every close run in the insert's
  transaction (`store_fact(after_insert=...)`), under per-slot advisory
  locks (always the subject's name or owner, and its resolved entity too when
  it has one, taken in a fixed order, so two writers that resolved it
  differently still share a lock) that re-reads the slot; a value another writer stored
  meanwhile restarts the decision. When writers keep colliding past the
  restarts, the fact is stored, nothing is closed, and an open conflict is
  recorded against every value then current: concurrent values end with one
  current, or with every extra value in a recorded conflict the next write to
  the slot resolves.

**Trust order** (`graph_schema.AUTHORITY_ORDER`: operator-confirmed,
user-stated, CRM, tool, agent-generated, external) decides whether a change
may close a value or file history against it, on the slot path and the
classifier path alike: a source ranked below the value's own does not. A
fact with no recorded origin (written before origins existed, so possibly a
user's own statement) is closed only by a user statement or the operator,
never by CRM, a tool, an agent or an external source; a caller that records
no origin either keeps the old behaviour. When the order forbids a change,
the new fact is stored overruled by the kept fact (inactive, `superseded_by`
it) and the result's `action` is `kept_authority` (`kept_confirmed` for an
operator-confirmed value); the same sentence seen again reuses that row
rather than adding one. The write path counts it in `facts_skipped`.

**Different subjects on the similarity path.** A match whose entity names
share no word with the new fact's, and that does not resolve to an entity the
new fact names, is stored beside it with no model call ("She lives in Boston"
of one person, "She lives in Denver" of another). "Alice Smith" and "Alice"
share a word and still reach the classifier; facts with no entities (first
person) do too.

**Forget** works on a replaced value too (the Helm's Memory page): its
preview lists it (`replaced: true`, `would_deactivate`), the forget marks it
`metadata.forgotten`, keeps its validity bound, and it is never shown again;
a second forget is a 409.

Corrections and forget requests retire consolidation summaries with exact
source links, linked episodes and insights in the same transaction. A new
insight records the IDs of uncited prompt inputs separately from citations.
A change to either can retire the insight, even when the remaining facts
support it. An older insight with no draft input record can be traced only
through its citations. When the evidence changes before publication, insight
discovery reports `skipped_stale` separately from `deduped`.

The preview counts the named fact, active copies, linked summaries,
episodes and insights. An edit or forget returns the IDs of automatic
copies and summaries actually retired, separately. Earlier inputs folded into a withdrawn summary may
stop appearing in current recall.

For facts extracted from chat, changing the text or forgetting the fact
also withdraws the exact messages cited by the extractor from memory
search. The stored conversation, message IDs and range must agree.
A reply immediately after the cited user message can repeat it, so the
index omits that reply too. The change rebuilds affected passages from
the remaining messages. Surviving exchanges keep their order. A gap
in the index keeps search from joining the passages on either side
of a withdrawn exchange, even after another message arrives.
An unchanged window keeps its vector. Changed passages are searchable
by keyword immediately. The nightly backfill
embeds their remaining text and any retained window missing a vector.
It only updates a row when its ID and text still match. A delayed
extraction or index refresh cannot add the withheld text back from
those messages.

A single message can give a home city and a flight date. Changing the
date keeps the city. Genus checks each automatic fact in the same scope
that cites those messages for a repeat of the old claim. It compares the
subject, attribute and value when it can identify them, then looks for
repeated phrases when it cannot. Confirmed facts stay available. A shared
citation by itself does not retire a fact. The Forget preview lists
affected rows. After editing or forgetting, the page shows how many
copies and summaries were marked inactive.

The chat transcript is still available for display. Manual notes, an
unrelated conversation, an unrecognized paraphrase or a record without
precise source links can still repeat the old wording. This change applies to new edits and
forget requests. It does not rewrite past withdrawals. Apply migration
212 before starting the new engines. If you roll back, keep the column
and pause chat indexing until you restore a reader and writer that
respect the withdrawal marks.

An operator-confirmed match (`metadata.operator_confirmed`, set by an edit in
the Helm) is never superseded: the new fact is stored superseded by it and the
result's `action` is `kept_confirmed`. Prune, consolidation, dechurn and resolution capture skip
confirmed facts too. `update_fact` re-embeds a changed text, sets
`metadata.embedding_stale` if the embedding fails, and merges `metadata` rather
than replacing it. The writer reads only active facts. If the fact is retired
or its text or category changes between the read and the write, even a
metadata-only update returns `concurrent_change`. Read the current fact before
deciding whether the edit still applies. A new score alone leaves the update
eligible and a metadata-only edit retains that score.

```python
from robothor.memory.conflicts import resolve_and_store

result = await resolve_and_store(
    fact={"fact_text": "The team switched from Redis to Memcached", ...},
    source_content="...",
    source_type="email",
)
# result["action"] is one of: "stored", "skipped", "superseded", "reinforced",
#   "kept_confirmed", "kept_authority", "supersede_skipped", "stored_history"
# If superseded: result["old_id"] points to the fact that was deactivated
#   (a slot change also lists every closed value in result["old_ids"])
```

## Lifecycle

Every fact has lifecycle columns that drive autonomous maintenance:

| Column | Purpose |
|--------|---------|
| `access_count` | Incremented each time recall returns the fact to an agent |
| `last_accessed` | Set to now each time recall returns the fact (insert time until then) |
| `importance_score` | LLM-judged (0.0-1.0); 0.5 until judged |
| `decay_score` | Computed: recency + fading access + reinforcement + importance + utility |
| `reinforcement_count` | Incremented when fact is confirmed by new evidence |
| `outcome_failures` | Failed runs whose recalls returned the fact |
| `outcome_successes` | Successful runs whose recalls returned the fact (migration 190) |
| `outcome_citations` | Successful runs whose answer used the fact (migration 190) |
| `utility` | Computed nightly from the three outcome counts, in (-1, 1) (migration 190) |

**Decay formula:**

```
days_since_use = hours_since_use / 24
recency = 0.5 ** (hours_since_use / 72)                        # 72h half-life
access_boost = min(ln(1 + access_count) / 5, 0.3) * 0.5 ** (days_since_use / 30)
reinforcement_boost = min(ln(1 + reinforcement_count) / 5, 0.2)
importance_floor = importance_score * 0.4
utility_term = 0.3 * utility             if utility >= 0       # at most +0.3
               max(-0.4, 0.6 * utility)  if utility <  0       # at most -0.4
score = clamp(max(importance_floor, recency) + access_boost + reinforcement_boost
              + utility_term, 0, 1)
```

A fact with high importance can never fully decay (importance_floor). Use
resists decay, but use fades: the access boost halves every 30 days since the
last use, so a fact recalled once a year ago scores as if it had never been
recalled. Utility replaces the old failure-only penalty with one signed term,
so failures are not counted twice. The failure side is never milder than the
old 0.1 per failure and reaches the old 0.4 cap at four failures, as before.

**What counts as use.** A fact is used when recall returns it to an agent: the
`search_memory` tool (every fact row it returns) and warm-up entity recall
(every fact it injects into the preamble, interactive and goal recall alike).
Each raises `access_count` by one and sets `last_accessed` to now, so recency
is time since last use, not age. `search_facts` itself never writes; the two
call sites do (`robothor.memory.outcomes.record_fact_access`, by fact id, or
for warm-up's v2 recall, which returns no id, by the fact's content hash), and a caller
that must have no side effects passes `record_access=False` to
`_search_memory` or `_build_entity_context`. The eval harness calls
`search_facts` directly and records nothing. Benchmark runs record nothing.

The write never slows or fails recall. The search tool hands it to a tracked
background task that runs it in a worker thread; warm-up hands it to its
deferred writer. A failed write is logged and the results are returned as
they were.

**History from before recall was recorded.** Migration 094's
`access_count_shadow` and `last_accessed_shadow` hold the use history
`scripts/memory_decay_backfill.py` recovers from `fact_access_log`. Decay and
prune read the greater of each live column and its shadow, so that history
counts without double-counting a search hit that is both logged and recorded.
Retrieval ranking reads neither: it reads `utility` (below).

**Prune.** A fact is retired when its decay score is below 0.1, its
importance below 0.3, and it has not been used recently enough to matter —
never recalled, or last recalled more than 90 days ago (three access-boost
half-lives) — outside the protected categories (decision, preference,
resolution) and operator-confirmed facts, which are never pruned. A fact
recalled last week keeps its recency and boost and stays. Positive utility
protects in proportion: it lifts the decay score by up to 0.3, so a fact that
has helped runs stays above the threshold however long ago it was last
recalled, while a fact with low utility gets no such lift.

The first deep maintenance pass after upgrading to this rule retires, in one
go, every low-importance fact last used more than 90 days ago that the old
never-fading boost had kept. The retirement is a soft `is_active = false`, as
for every prune, and can be reversed.

### How memories strengthen and fade

A memory grows stronger when a successful run's answer uses it, weaker when
the runs that recalled it fail, and not at all for merely being recalled —
even in runs that went well.

1. **Recall is logged per run.** Each fact `search_memory` returns is written
   to `fact_access_log` with the run's id (warm-up injections count as use but
   are not run-attributed).
2. **The run's end decides the credit** (`robothor.engine.run_outcome_attribution`,
   called by `delivery.deliver` for scheduled, hook and workflow runs):
   - a run that failed adds one to `outcome_failures` of every fact it
     recalled;
   - a run that *succeeded* — status `completed`, no error, not stopped on its
     budget, non-empty output — adds one to `outcome_citations` for each fact
     its answer **used**. It also adds one to `outcome_successes` of every
     fact it recalled, but that count is a record, not credit: a search
     returns about ten facts and the answer uses few of them, so crediting all
     of them would let a fact rise by being returned;
   - a timeout, cancellation, skip or pending run adds nothing.

   A fact counts as **used** when one of its distinctive values appears as a
   whole word in the run's final output and was not already in the task text
   (`robothor.memory.utility.is_cited`). Distinctive values are email
   addresses, URLs, identifiers mixing letters and digits of four or more
   characters (an invoice, ticket or order number, a version), and bare
   numbers of five or more digits. Ordinary words, shorter numbers, numbers
   with a unit or ordinal, clock times, calendar dates and bare years never
   count. A value the run read from a tool result also matches; only the task
   text is excluded. Each run counts once per fact, however
   many times it recalled it. Benchmark runs credit nothing.
3. **The nightly decay pass computes utility** per tenant from the counts
   (`robothor.memory.utility.compute_utility`):

   ```
   utility = (citations - failures) / (citations + failures + 2)
   ```

   No evidence gives 0. Utility always lies strictly between -1 and 1. Every
   added use or failure moves it less than the one before. Plain successes do
   not enter it, so they neither raise a fact nor offset its failures.
   The counts live on the fact, so they survive the access-log roll-up.
4. **Trust.** A fact whose `origin` is `external` or `inferred` earns no
   positive utility; its failures still count. Until the graph schema adds
   the `origin` column, every fact is eligible.
5. **Ranking.** In the recall blend, utility took over the 0.05 weight raw
   `access_count` used to have
   (`0.55 relevance + 0.25 recency + 0.15 importance + 0.05 × utility / 2`).
   Ranking by retrieval count made popular facts more popular; it no longer
   counts. Relevance stays dominant: utility spans 0.05 of blend at most, so
   no utility lifts a fact over one more relevant by more than
   `0.05 / 0.55 ≈ 0.09` (`UTILITY_RANK_MARGIN`), other signals equal.

The constants live in `robothor/memory/utility.py`, `lifecycle.py`
(`ACCESS_BOOST_HALF_LIFE_DAYS`, `PRUNE_RECENT_USE_DAYS`) and `facts.py`
(`BLEND_WEIGHTS`). `utility.apply_edge_utility` maps a fact's utility change to
a bounded weight change for the graph edges it supports; the graph wires it.

**Importance scoring.** The judge scores only facts whose importance nobody
has judged or set: no `metadata.importance_scored_at` marker, and a score
still exactly what reinforcement alone gives from the 0.5 default
(`LEAST(0.5 + 0.05 × reinforcement_count, 1.0)`). A score set any other way —
an earlier verdict, a resolution's 0.85, the importance a consolidated fact
inherits — is never overwritten. The judge's score is stored with the
reinforcement the fact has earned added on top (same 1.0 cap), and the fact is
marked. A neutral 0.5 on a fact never reinforced is not marked, because the
judge also returns 0.5 on a timeout; rewriting it is a no-op, and it is
retried. A reinforced fact is marked whatever the verdict. Unjudged events
older than 30 days are scored 0.3, plus their reinforcement, without the
judge, and marked.

A background score applies only while the original statement is still active
and eligible. A correction, withdrawal or deliberate priority change during
scoring discards the late result. Reinforcement of unchanged text still counts.

A text correction clears a marked automatic score in the same transaction.
The new wording starts at the default plus previous reinforcement. An edit
to entities alone keeps the score. Unmarked priorities are preserved.

```python
from robothor.memory.lifecycle import compute_decay_score, run_lifecycle_maintenance

# Manual decay computation
score = compute_decay_score(
    last_accessed=some_datetime,
    access_count=5,
    reinforcement_count=2,
    importance_score=0.8,
    utility=0.25,
)

# Run full maintenance (score importance, update decay)
stats = await run_lifecycle_maintenance()
# {"facts_scored": 12, "decay_updated": 350}
```

## Consolidation

Genus groups similar facts (cosine similarity >= 0.8) and drafts a summary. When the consolidation guard is enabled, it removes facts that already have three successive replacements leading to them. These facts stay active. A group that falls below the minimum size skips generation.

Before saving, Genus locks the original facts in ID order and checks that they still describe the same information and are still eligible. If a source changes, reaches the replacement limit during drafting or is no longer eligible, the entire draft is discarded. A summary matching an existing fact also leaves the sources alone.

A successful save records the exact source IDs, copies their graph evidence, retires the originals and updates the affected relationships in one database transaction. If a write fails, none of those changes commit.

If the local model reports `done_reason: length`, consolidation discards the incomplete summary and leaves the original facts active. This applies even if the last sentence looks complete. A response without a stop reason is handled as before. If generating the summary raises an exception, both daytime and nightly maintenance skip that group and keep the original facts active. Neither treats the first fact as a summary of the others. A pass marks individual unmatched facts processed only when it examined them. A fact edited while maintenance is working stays pending, and a later change to its text or category requeues it.

If a summary duplicates an existing fact, the worker marks the unchanged group examined and keeps the originals searchable. When a daytime pass fails to generate or save a summary, it keeps a Redis hint for up to eight groups. Each hint contains source IDs and evidence fingerprints and expires in 24 hours. The next daytime pass uses normal discovery if at least three eligible facts are pending. It also retries hinted groups with no member attempted in that pass. Below the threshold it retries only the hinted groups. Reading a fact or marking it examined overnight does not cancel it. Changes to the evidence, retirement or the replacement limit do.

After a second failure, or if the retry cannot be queued, the worker marks only the still-matching group examined. An edit racing the write stays eligible. Examined originals can still match new facts or be considered overnight. Losing the hint before the next pass can lose a below-threshold retry or restart the attempt count during ordinary discovery.

Maintenance reports successful publications in `consolidation_groups`. A change in evidence or an existing matching fact counts as `consolidation_deferred`. Generation and publication failures count as `consolidation_failures`. The worker continues with later groups and marks the run `partial` when some work failed. A held lifecycle lock yields `skipped`. If the entire run raises, the result is `failed`.

```python
from robothor.memory.lifecycle import find_consolidation_candidates, consolidate_facts

groups = await find_consolidation_candidates(min_group_size=3, similarity_threshold=0.8)
for group in groups:
    result = await consolidate_facts(group)
    print(f"Merged {len(result['source_ids'])} facts into: {result['consolidated_text']}")
```

## Three-Tier Operations

```python
from robothor.memory.tiers import store_short_term, search_all_memory, run_maintenance

# Short-term (48h TTL)
mid = store_short_term("Meeting notes from standup...", content_type="conversation")

# Search across tiers (results sorted by similarity, tagged with tier)
results = search_all_memory("standup decisions", limit=10)

# Maintenance: archive expiring short-term, prune expired, run lifecycle
stats = run_maintenance()
# {"archived": 3, "deleted": 15, "lifecycle": {"facts_scored": 5, "decay_updated": 200}}
```

## Knowledge Vault (verbatim store, RIP 12)

`memory_facts` is LLM-extracted, so values are paraphrased — fine for "Alice
prefers Redis," unsafe for an account number or a credential. The Knowledge
Vault (`robothor/memory/vault.py`) preserves values **byte-for-byte**. It is
**not** the secrets vault (`robothor.vault` / `vault_secrets`); it is a
searchable, tenant-scoped memory store.

Safety invariants:

- Only the **caption** is embedded — the value is never vectorized.
- `memory_vault_search` returns captions + ids only, **never a value**; reading
  a value requires `memory_vault_get`, which writes a `vault_access_log` row.
- `high` sensitivity values are encrypted at rest (AES-256-GCM via the shared
  `robothor.vault.crypto` master key); `low`/`medium` keep `value_exact`
  plaintext. A DB `CHECK` enforces exactly one of `value_exact` / `value_enc`.

```python
from robothor.memory import vault

# Store exact reference data (high → encrypted at rest)
await vault.store_vault_entry("FakeVendorCo support line", "555-0142 ext 7",
                              entry_type="contact_info", sensitivity="low")
# Find by description (no value returned), then read the exact value (audited)
hits = await vault.search_vault("vendor phone number")
vault.get_vault_value(hits[0]["id"])  # {"value": "555-0142 ext 7", ...}
```

Tools: `memory_vault_store`, `memory_vault_search` (readonly), `memory_vault_get`.
Gated by `ROBOTHOR_RIP_12_ENABLED` — tools stay dark and the table inert until
the operator opts in (restart the engine after toggling). Global kill switch:
`ROBOTHOR_DISABLE_ALL_RIPS=1`.

## Intent Memory (prospective, RIP 14)

Everything above is *retrospective*. `memory_intents` (`robothor/memory/intents.py`)
models what the operator is *working toward* and persists it across sessions, so
the main agent's heartbeat can advance standing objectives instead of only
reacting. It's parallel to `session_goal` (per-run, evidence-gated); intents are
longer-lived business objectives.

Confirmation model:

- `stated` intents (the operator/agent declared them) are `active` immediately.
- `inferred` intents (proposed by the nightly `infer_intents_from_facts` LLM pass)
  start as `proposed` and only become `active` via `confirm_intent(id, token)` with
  a valid HMAC token (`ROBOTHOR_INTENT_HMAC_SECRET`) — the agent never
  auto-activates a goal it invented.

The top active intents are injected into the warmup preamble (`active_intents`
section). When a `session_goal` linked to an intent completes, the intent's
`last_advanced_at` is bumped (loop closure); intents idle > 30 days go `dormant`.

Tools: `intent_add`, `intent_search` / `intent_list` (readonly), `intent_advance`.
Gated by `ROBOTHOR_RIP_14_ENABLED`.

## Knowledge Graph

Entities are upserted (mention_count increments on conflict). Relations link entities with typed edges.

```python
from robothor.memory.entities import (
    upsert_entity, add_relation, get_entity, get_all_about,
    extract_and_store_entities,
)

# Manual entity creation
alice_id = await upsert_entity("Alice", "person")
acme_id = await upsert_entity("Acme Corp", "organization")
await add_relation(alice_id, acme_id, "works_at", confidence=0.9)

# Get everything known about an entity
info = await get_all_about("Alice")
# {"entity": {..., "mention_count": 5}, "facts": [...], "relations": [...]}

# Auto-extract from text
stats = await extract_and_store_entities("Alice at Acme uses FastAPI", fact_id=42)
# {"entities_stored": 3, "relations_stored": 2}  # counts what was STORED
```

### Junk names and batch safety

`upsert_entity` returns `int | None`. It returns `None` — never a numeric
sentinel — for a name that cannot be a real entity: a bare UUID (the extractor
occasionally echoes a row id back as a name) or fewer than two characters after
stripping. Callers must test `is not None`, not truthiness: entity id `0` is a
valid id, and a truthy sentinel like `-1` would pass an `if entity_id:` guard
and then be rejected by the `memory_relations` foreign key.

`add_relations_batch` is hardened to match. Rows whose endpoints are not valid
entity ids are dropped before the insert, and a chunk Postgres still rejects is
retried row by row inside a savepoint, so one bad row costs one relation instead
of the whole batch. Every drop is logged at WARNING with a count.

### Graph schema

The memory graph foundation migration (`crm/migrations/*_memory_graph_foundation.sql`) adds the schema that links facts to
entities by identity rather than by name, and gives edges time, evidence and
trust. Code written before it reads and writes exactly as before. The first
writer of the new tables is [Identity](#identity): it links CRM records to
entities and records resolution decisions and mentions. Every new table has
a `tenant_id` referencing `crm_tenants`, the forced `tenant_isolation`
row-level-security policy, and stays with its tenant when a workload moves
(`genus tenant move-workload`).

**`memory_resolution_decisions`** records each decision that a surface form (a
name as it appeared in a fact) refers to an entity: the surface form, the
entity type if known, the entity it resolved to (`resolved_entity_id`, NULL
when it was deliberately left unresolved), the `method`, a `confidence`
between 0 and 1, the `evidence` the decision rested on (JSON), and
`decided_at`. Merging two entities never rewrites ids: a decision found wrong
is reversed by setting `reversed_at`, and points at the decision that replaced
it through `superseded_by`. Methods: `strong_key` (an email, phone or other
unique identifier), `full_name`, `context`, `llm`, `exact`, `operator` and
`backfill`.

**`memory_mentions`** is the fact-to-entity join: one row per mention, with
the fact, the entity (NULL while unresolved, or once its entity is deleted),
the surface form and type, and the decision that resolved it. Deleting a fact
deletes its mentions. A fact has at most one mention per surface form (case
ignored): the graph keys migration (`crm/migrations/*_memory_graph_keys.sql`)
makes `(fact_id, lower(surface_form))` unique, so writing a mention twice is a
no-op.

**`memory_relation_evidence`** lists every fact supporting an edge, keyed by
`(relation_id, fact_id)`. The migration copies each edge's existing
`memory_relations.fact_id` into it; the [write path](#write-path) adds a row for
every fact that states the relation.

**`memory_relations`** gains:

| Column | Meaning |
|--------|---------|
| `predicate` | The canonical relation; `relation_type` keeps the phrase as extracted |
| `valid_from`, `valid_to` | When the relation held in the world (event time) |
| `recorded_at`, `expired_at` | When the system started and stopped believing it. `recorded_at` is NULL on edges from before the migration; read it as `created_at` |
| `is_active` | `TRUE` until the edge is retired (defaults `TRUE`) |
| `retired_reason` | `ended` (it held, then stopped), `refuted` (it was wrong) or `evidence_merged` (its evidence moved to another edge) |
| `origin` | Who asserted it (below) |
| `weight` | Learned usefulness for retrieval, `1.0` by default |

Active edges are indexed per endpoint for neighbourhood expansion.

**`memory_facts`** gains `origin`, `event_time` (when the thing happened, as
opposed to `valid_from`, when the fact became true as recorded) and a scope.
A shared fact's content hash is unchanged; a private fact's includes its scope
(see [Write path](#write-path)), so no stored hash changes.

**`memory_entities`** gains the CRM record it is about (`crm_person_id`,
`crm_company_id`, cleared if that record is deleted), an `embedding`, a scope,
and an index on `(tenant_id, lower(name))`. When `genus tenant move-account`
moves an account's CRM contact to another tenant, a memory entity linked to
that contact stays with its tenant's memory and its `crm_person_id` is cleared
(the report lists it under `links_cleared`); the link does not refuse the move.

**Scope** (`scope_kind`, `scope_id` on facts and entities): `shared` (the whole
tenant, the default, no `scope_id`), `user` or `agent` (private to the owner
named in `scope_id`, which is then required).

**Origin and authority.** Origin records who asserted a fact or an edge. When
claims disagree, or recall is filtered, they rank in this order, most trusted
first:

1. `operator_confirmed` — the operator confirmed it
2. `user_stated` — a user said it
3. `crm` — it comes from the CRM record
4. `tool` — a tool returned it
5. `agent_generated` — an agent produced it
6. `external` — an outside source (a web page, an inbound message)
7. `inferred` — the system derived it (edges only)

A row from before origins existed has no origin and ranks as
`agent_generated`. Only the first three are trusted for automatic recall. The
lists, the order and the helpers that rank by them (`authority_rank`,
`least_trusted`, `is_trusted_for_auto_recall`) live in
`robothor/memory/graph_schema.py`; a test keeps them equal to the database's
CHECK constraints.

### Identity

`robothor/memory/identity.py` decides which entity a name in a fact refers to.
A wrong merge would attribute one person's facts to another, so it is
conservative: when the evidence does not single out one entity, the name stays
**unresolved**, and the decision records the candidates so a later pass or the
operator can settle it.

**CRM records are the canonical nodes.** `sync_crm_entities(tenant_id)` gives
every live CRM person and company in a tenant exactly one entity, linked by
`crm_person_id` / `crm_company_id`, and named with the CRM full name or
company name. No CRM contact data is copied into memory: no email, channel
handle or domain becomes an alias, because `get_entity` applies no data scope
and the CRM withholds those fields from restricted readers. Nickname variants
are never added either. An unlinked entity with exactly the same name and type
is linked rather than duplicated (recorded as a decision with method `exact`),
unless two CRM records share the name. When the name is already taken by
another record's entity, the new one is named
`<name> #<first 8 characters of the CRM id>` and carries the plain name as an
alias, so a bare mention of that name stays ambiguous. A CRM person whose name
is not a full name (one token, or an initial at either end) never takes over an
existing entity and is always named that way, without the bare name, so an
entity built from every "Alex" is never anchored to one CRM record. When a
record is renamed, its previous full name stays as an alias, because facts
already use it. The CRM data layer keeps the link current on every create,
update and merge, through `robothor/crm/hooks.py`, after its own commit. A
failure there never fails the CRM write. The nightly lifecycle pass runs the
full sync for every tenant. It catches writes that bypassed the data layer,
and people merges whose hook failed, which it finds from the merge note the
data layer writes. Company merges leave no note, so a failed company-merge
hook is not repaired. Memory never writes to the CRM.

**Resolution** (`resolve_mentions(tenant_id, mentions, *, cur=None)`) is
synchronous, makes no model call, and can run inside the caller's
transaction. Rules, first match wins:

| Rule | Resolves when | Method | Confidence |
|------|---------------|--------|------------|
| Strong key | A CRM id, an email the CRM holds, or a `contact_identifiers` channel identifier (`"<channel>:<identifier>"`) names one record. An email written as the name counts. Keys that disagree leave it unresolved | `strong_key` | 1.0 |
| Full name | Two or more tokens, neither end an initial, matching exactly one entity of a compatible type by name or alias, ignoring case and whitespace | `full_name` | 0.95 |
| Context | A full name matching several entities, or only a nickname variant ("Bob Rivera" for "Robert Rivera"), with exactly one candidate supported by the same organisation (in the context or named in the same fact), the same email domain (not a free-mail domain), or an earlier mention in the same conversation | `context` | 0.85–0.9 |
| Single token | A first name, nickname, initials, or a name with an initial at either end: only by a strong key, or when exactly one candidate already appears in the same conversation and it is not the operator | `context` | 0.75 |
| Provisional | No candidate at all, and a full name or a known non-person type: a new unlinked entity. Never a person from a single token, never an entity of unknown type | `exact` | 1.0 |

A single-token organisation name ("Globex") that matches exactly one
organisation resolves with method `exact`. A person name never resolves to an
organisation, and the reverse is also true. A name of unknown type that both a
person and an organisation carry stays unresolved. Entities whose CRM record
was deleted are not candidates, and they also stop a duplicate from being
created. The operator, found through `get_owner_person`, is reached by strong
key or full name, never by a first name.

"The same conversation" means an active fact with the same
`metadata->>'session_key'` that mentions the candidate under a live
`strong_key`, `full_name` or `operator` decision. Only facts the write itself
may see count: shared ones, private ones of the write's own scope, and none
with another person's `person_id`. The write's scope comes from the mention's
context (`scope_kind`, `scope_id`, `person_id`). Without it, only shared,
unscoped evidence is used. This module never sets a fact's `person_id` or
scope.

**Decisions are recorded once.** Every mention gets a decision row, or reuses
a live one with the same tenant, surface form (ignoring case and whitespace),
entity type, resolved entity, method and basis. The basis is the evidence the
decision rests on: the candidates and the matching context, or the reason it
was left unresolved and the conversation. Re-ingesting the same text adds no
rows. `write_mentions` writes the `memory_mentions` rows for a fact, at most
one per surface form.

**Reversal.** `reverse_decision(tenant_id, decision_id, *, reason,
new_entity_id=None, fact_ids=None, dry_run=False)` works at one of two scopes.
A decision is shared by every mention it resolved the same way, so the scope
matters:

- **Some facts** (`fact_ids`). Only this decision's mentions on those facts
  move, onto a new `operator` decision that applies to them alone. The shared
  decision stays live for every other mention, and future mentions are not
  affected. This is how an unresolved name is settled.
- **The whole decision.** It sets `reversed_at`. When `new_entity_id` is given,
  it records an `operator` decision and points `superseded_by` at it. Every
  mention under the decision moves to that entity, or to NULL. From then on the
  name never resolves to the rejected entity, unless a later live operator
  decision chooses it again. Three kinds of decision cannot be redirected this
  way and must be corrected per fact: one that left its name unresolved, a
  `context` decision (it rested on one conversation or organisation), and one
  whose name is not a full name (a first name may only resolve on
  conversation evidence).

`dry_run` returns the same report and writes nothing. The report lists the
mentions moved, their facts, and the relations those facts support: the
derived rows to rebuild. The same list is stored on the decision it writes.

A CRM merge is recorded the same way: a decision resolves the loser's entity
to the keeper's, and nothing rewrites mention ids. A later decision records
how the merge shaped it, judged on the match the rules decided on:

- `via_merge`: it reached the keeper only through the loser's name, alias or
  key. The mention named the loser.
- `merge_collapsed`: the keeper's own name or key matched equally, and the
  merge removed the loser as a competitor. This is the case of two CRM
  records with the same name.
- Nothing: the keeper matched on its own, and the merge added at most a weaker
  match (a nickname variant of the loser's name).

Reversing the merge decision moves `via_merge` mentions back to the loser's
entity and leaves `merge_collapsed` mentions unresolved, because the name no
longer singles anyone out. Everything else stays with the keeper. These moves
are per-fact operator decisions, so they neither bind nor block later
mentions. Those resolve by the ordinary rules: a bare name of two same-named
people whose merge was reversed goes to the one record still live in the CRM.
Identity therefore lives only in decisions and mentions. Entity rows are never
merged, and there is no canonical-entity lookup.

**Backfill.** `backfill_mentions(tenant_id, *, dry_run, batch_size=500,
resume_from=None)` turns the names in existing `memory_facts.entities` into
mentions. It walks active facts in id order, one transaction per batch, under
a per-tenant advisory lock. Context comes from the other names in the fact, its
conversation and its scope. Its `person_id` is a strong key for the one
person-typed name it carries, and only when that name is the CRM person's full
name. The job returns `last_fact_id` so that it can resume. A dry run writes
nothing: each batch is read-only. It reports counts by method, every unresolved
name with its candidates, the provisional entities it would create, and the
evidence of each `full_name` and `context` resolution. The schema has no unique
key on a fact's mentions, so the backfill enforces one per surface form in
code. Run `sync` first: the report counts CRM records still without an entity.

```bash
genus memory-identity sync --tenant <tenant> --dry-run
genus memory-identity backfill --tenant <tenant> --dry-run --json
genus memory-identity backfill --tenant <tenant> --resume-from 12000
genus memory-identity reverse --tenant <tenant> --decision 42 --reason "different person" --entity 7 --fact 1301
genus memory-identity reverse --tenant <tenant> --decision 42 --reason "different person" --all --dry-run
```

`reverse` needs either `--fact` (repeatable) or `--all`.

**Read side.** `find_entity(tenant_id, name, entity_type=None)` is a pure
lookup by the same rules, and records nothing. It matches an exact name or
alias of one shared entity, and returns several matches as an `Ambiguity`. It
does not answer an email: a reader would learn which CRM person owns it. `get_entity` uses it first and falls back to the
best-connected entity of that name. It names its columns, so the embedding is
never returned.

### Write path

Every way of storing a memory goes through one function,
`robothor.memory.write_path.write_facts(facts, *, source_content, context,
conflict_check=True, deadline=None)`, or `ingest_text(content, context, ...)`,
which extracts first and then calls it. The writers routed through it:
`ingest_content` (and through it the bridge's `/memory/store` and the
orchestrator's `/ingest`), conversation ingest (its own extraction, then
`write_facts`; see [Conversation facts](#conversation-facts)), the `store_memory` tool (and
the MCP `store_memory`), the deferred write jobs (`MEMORY_ASYNC_WRITE`),
`record_resolution`, breadcrumb promotion, and nightly and intra-day
consolidation (`write_derived_fact`). For each fact:

1. the quality gate, as `store_fact` has always applied it;
2. conflict handling (`resolve_and_store`: dedup, reinforce, classification,
   supersession, operator-confirmed protection), searching only facts of the
   same scope. `record_resolution` and breadcrumb promotion opt out, as before;
3. the row, with its `origin`, `event_time` and scope;
4. its mentions, resolved by [Identity](#identity) and written to
   `memory_mentions`;
5. each relation it states between two resolved mentions: the edge is upserted
   (`relation_type` is the phrase, `predicate` its lowercased, underscored
   form; a new edge's `fact_id` is this fact) and an evidence row ties it to
   this fact. A relation with an unresolved endpoint creates nothing and is
   counted (`relations_unresolved`).

**One extraction.** A single model call returns, per fact, its text, category,
confidence, typed mentions (the six entity types), the relations it states, and
`event_time` when the text states or clearly implies when it happened (an ISO
date or date-time, otherwise null). The schema is strict. There is no separate
entity-extraction call on any write path (`extract_entities` and
`extract_entities_batch` remain for their direct callers). A writer that does
not extract (`record_resolution`, breadcrumbs) gets as mentions the names of
known shared entities its text contains. `memory_facts.entities` is still
filled with the mention names.

**Extraction failure.** When extraction fails (a timeout, an answer that is not
the JSON asked for, a model error), the result reports `extraction_failed` and,
for content someone submitted to be kept (`store_memory`, the write jobs, the
ingest routes), the raw content is stored as one fact
(`metadata.extraction = "fallback_raw"`, with `extraction_error`). Conversation
ingest stores no raw transcript: the turns are left for the next run to extract
again (the watermark does not move). When the model answers and finds nothing,
nothing is stored, except by `store_memory` and the write jobs, which keep the
raw content as they always did.

**Storage failure.** A fact the quality gate declines is `facts_refused`. A fact
that could not be stored because something broke (the embedding service, the
database) is `facts_failed`, with the reason in `errors`, and no caller records
the write as done: `ingest_content` raises `MemoryWriteError` (conversation
ingest then leaves its watermark, so the turns are retried), a write job is
marked `failed` with the error, a breadcrumb is kept for the next promotion, and
`store_memory` answers with an `error` when nothing was kept. A stored fact
whose mentions or relations could not be written is counted in `graph_errors`,
which `ingest_content` and `store_memory` return.

**Origin**, from the source, by `origin_for(source_channel, content_type,
role=)`. A conversation is extracted with both speakers in view and each fact
is written with its speaker's role, decided by the turns it cites, never by the
model alone (see [Conversation facts](#conversation-facts)):

| Source | Origin |
|---|---|
| A person's turn (`role="user"`) | `user_stated` |
| The assistant's turn, or what an agent writes (`role="assistant"`, `store_memory`, `record_resolution`, breadcrumbs) | `agent_generated` |
| A tool result (`role="tool"`) | `tool` |
| Channel `crm`, no speaker | `crm` |
| Channels `email`, `discord`, `telegram`, `gchat`, `voice`, `camera`, no speaker | `external` |
| Channels `cli`, `api`, `mcp`, `conversation`, or any other, no speaker | `agent_generated` |
| Content type `email`, `web`, `webpage`, `web_page`, `document`, `upload`, `uploaded_document`, `pdf`, `attachment`, `external`, whoever relays it | `external` |

When two rows apply, the less trusted wins, so relaying never raises trust. A
derived row takes the least trusted origin of its inputs: a consolidated fact
built from a user-stated and an external fact is external.

Trust is never taken from the caller. No write is `operator_confirmed`: that is
the operator's own edit of a stored fact (the bridge's memory-fact edit route),
and an `operator_confirmed` key in a writer's metadata is dropped, so ingest
cannot mark a fact confirmed either. The orchestrator's `/ingest` route is not
authenticated, so the channel it is told is only a claim: what it stores is at
most `external` (`origin_cap` on `ingest_content`).

**Edge origin.** An edge's `origin` is the most trusted origin among the facts
supporting it (active ones first), recomputed whenever evidence is added: a
relation a user stated stays user-stated when an email repeats it. Each
evidence row keeps its own fact, so a reader that must be strict checks the
origin of every supporting fact.

**Scope.** Facts are stored `shared` unless the writer passes a scope (`scope=`
on `ingest_content`, `store_memory_content` and `WriteContext.for_source`).
Conversation ingest is the one writer that does: a conversation's facts take
the conversation's own scope, the one its segments have
(`segments.session_scope`: `person:{id}`, `user:{uid}`), so what a person said
in a private conversation is recalled for that person only, as the verbatim
turns are. Scheduled runs, sub-agents, workspace runs and other members no
longer recall facts learned in one-to-one conversations from this release on.
Facts the previous ingest wrote stay `shared` until the operator runs the
[backfill](#conversation-facts). Every other writer still stores `shared`. What the mechanism
guarantees, tested:

- *Hash.* The content hash (`drift.compute_fact_hash`, unique among active
  facts per tenant) covers a non-shared fact's scope: its person slot holds
  `scope:{kind}:{scope_id}`, which no `person_id` can equal, so a private fact
  never shares a digest with any shared row, even one whose `person_id` names
  the same person. A shared fact hashes as it always did. `update_fact` and the
  bridge's edit route hash with the row's scope, so an edited private fact stays
  private. An older release editing a private fact recomputes without the scope
  and records drift (refusing the edit in enforce mode), which fails safe. So the
  same text stored shared and private, or private to two people, is two facts.
- *Conflicts.* The similarity search behind reinforcement, deduplication and
  supersession only sees facts of the same scope.
- *Consolidation.* A consolidation group never mixes tenants or scopes; the
  consolidated fact takes the group's scope. When the consolidated text is one
  of the members' own (consolidation falls back to the first member's text if
  the model fails), nothing is derived and no member is retired.
- *The graph.* No reader yet filters edges by the scope of their evidence, so a
  private fact creates no node from its own text (its mentions resolve to
  existing nodes; a name that resolves to none is kept only on the fact, with
  no mention or resolution-decision row) and no edge; the relations it stated
  are kept on the fact (`metadata.graph_pending_relations`) and counted
  (`relations_private_deferred`).

**Latency.** `store_memory` makes the one extraction call (70 s budget) and,
when the fact's slot already has another value, up to `SLOT_CLASSIFY_MAX`
(3) slot-judge calls (3 in all across restarts; none for a repeat or a
multi-valued value), otherwise one classification when it has a similar
existing fact. All of them share what is left of the call's budget: each
gets only the remainder, and once it is spent no further pair is asked (the
unasked ones are recorded as open conflicts) and the fact is
stored as new (`conflict_checks_timed_out`, `metadata.conflict_check =
"timed_out"`), and nothing is superseded without the judge or the classifier. A fact with a slot costs one more statement (the slot
lookup) and, when it is stored, two more inside the insert's transaction (the
slot lock and re-read). Every database step runs off the event loop.

### Conversation facts

What people tell the assistant about themselves names no entity ("I prefer dark
roast", "I bought a road bike yesterday"), and the default extraction, which
requires a named entity, drops it. Conversation ingest
(`robothor/memory/conversation_ingest.py`) uses its own extraction mode
(`robothor/memory/conversation_facts.py`).

**When it runs.** After an ordinary web chat or Telegram exchange,
the background reader waits for that exchange's pending save. A final
turn can reach the reader even if the save outlasts the usual retry.
Reply delivery still runs independently of extraction. Cancelling the
reader leaves the save alone.

On one engine event loop, exchanges, individual messages, channel
updates and history clears for the same tenant and conversation run
in the order they reach the asynchronous store. For example, a slow
write finishes before a clear queued behind it. Clearing conversation
history does not withdraw previously learned facts. Use the Memory
page to review or forget those facts.

Separate processes and synchronous writers do not share this queue.
A cancelled wait or shutdown can leave a committed turn without an
immediate read. The next exchange can pick up turns past the watermark.
A pending write can be lost at exit. Plan-only turns, jobs, workflows
and subagents do not start this reader themselves.

**What it reads.** Only stored messages in `chat_sessions` and
`chat_messages` supply evidence. The history snapshot provides a hint
about the expected last message. Unsaved text cannot become evidence
through this reader. Each turn has its own message ID and time. Turns
are read in the instance's timezone (`ROBOTHOR_TIMEZONE`, falling back to UTC
if it is not a zone; no per-person timezone is stored). Sessions of any length
are extracted, the first exchange included. Workspace rooms are not extracted
and not read at all: their segments are read only by members, and a fact has
no room scope.

**One run at a time.** Each conversation has one watermark row in
`ingested_items` (`source_name = 'conversation_facts'`; its `content_hash`
holds `through|failures|failed_end|claim|claimed_until`, and its `fact_ids`
the message ids recently extracted). A run claims it under
`SELECT … FOR UPDATE`, so engine processes never extract the same window twice.
The claim lasts five minutes and is renewed after each window's extraction; a
run that cannot renew it writes nothing more. A run that finds the
conversation claimed looks again every 30 seconds for longer than a claim
lasts, and the holder, when it finishes, schedules a follow-up for turns
stored meanwhile. A watermark that does not parse is never read as zero: it
starts at the conversation's last message and logs an error. Every database
call runs off the event loop.

**Windows, each extracted once.** The turns past the watermark are split into
windows of at most 20 turns and 12,000 characters, in order; the model reads at
most 12,000 characters of a single turn, with a marker saying how much it did
not see. Each window is one model call, with the strict
`CONVERSATION_EXTRACTION_SCHEMA`; up to four earlier turns are shown read-only,
so a reply is read with what it answers. After a window is written the
watermark moves to its last message id. A failed extraction, or a fact that
could not be stored, leaves it there for the next run. A window the model
answered unusably (empty, cut short at its token budget, or not the JSON asked
for) three runs in a row, or that timed out six runs in a row (a timeout counts
half), is recorded as skipped (`conversation_facts_skipped`), logged with the
tenant's skipped count, counted in `windows_skipped`, and passed over. An
unreachable or erroring model server never counts and never moves the
watermark. `python -m
robothor.memory.conversation_skips --tenant <id>` lists the skipped windows and
their count; `--retry` extracts each again and clears it, leaving listed any
that still fail. A valid answer with no facts is final. `MEMORY_INGEST_SKIP_GENERATED` (default off) still leaves the
agent's own briefings out of the window.

**Follow-up runs, not waiting.** Rows written in the last five seconds, and
the user turn a fresh reply answers, are held back for a follow-up run: a lower
message id committed a moment later by a second writer on the same session
would otherwise fall behind the watermark. A follow-up is also scheduled when
the exchange that triggered the run is not stored yet, and when the backlog is
longer than one run's five windows, so it drains without waiting for the next
message. At most 20 follow-ups follow one exchange. Follow-ups live in the
process: one lost to a restart strands nothing, because the watermark never
passed the turns it was for, and the conversation's next run takes them. A
writer that stays open longer than the hold is covered too: the watermark row
remembers the last 400 message ids extracted and, as a floor, each watermark it
left. A row above that floor and at or below the watermark that is not
remembered is late: each run extracts up to 40 of them, once. A late turn the
model answers unusably is recorded as a skipped window at once. With nothing
remembered nothing is late, and ids too large for the list are never late.

**History before this release.** A conversation the previous ingest had seen
(its row under the conversation's tenant, or under the default tenant, where
it wrote them) starts past the last message it had seen, and every conversation
starts past turns older than the 90-day chat retention (they are still stored
only because an old fact quotes them), so history is not extracted again into
private copies. The daily retention sweep leaves this feature's rows in
`ingested_items` alone, so a conversation idle for months keeps its watermark. The facts that ingest wrote stay as they are,
`shared`, until the operator runs the backfill below.

**What the model is shown and asked.** Each turn starts at the margin as
`[n] <day date time zone> User|Assistant: text`; its further lines are
indented with `|`, so text inside a turn cannot pass for a turn of its own. It
keeps what the user says about themselves (preferences, what they own or
bought, plans, their situation and changes to it, events with their dates),
what the assistant recommended or listed with the items kept, and facts about
named things. A first-person statement becomes a fact about "the user"
(`about_user`), with no named entity needed. Per fact it returns the speaker,
the turn numbers it comes from, a `kind` (preference, possession, plan, state,
event, recommendation, other), an `event_time`, the `date_phrase` it was
taken from, and the `quote` of the turn the fact is drawn from.

**Trust.** Decided from the words of the turns, never by the model
(`_trust` in `robothor/memory/conversation_facts.py`). The owner's own text
is what the owner's turns say with every relayed span (below) removed; a turn
that follows one ending with a lead-in ("Here's the email I got:") is relayed
as a whole. Every other body of words in the window and its context is
another source, including an assistant turn, a guest's turn or a relayed
span. Facts that cite the same turn share its clause analysis for the
duration of that response. Each claim still gets its own speaker and
evidence checks. A fact is `user_stated` only when:

- the model says the user said it, every number it cites is a turn of the
  window, no cited user turn is a guest's, and its quote is not inside a span;
- no cited owner turn carries a relayed span at all. "I'm moving to Berlin.
  > I'm quitting my job." grants nothing, however the fact is worded, since a
  paraphrase of the paste cannot be told from the owner's own sentence;
- at least half of its content words are in the own text of the owner turns
  it cites. Content words are Unicode words in any script, stemmed; Han and
  kana are read in character pairs. Function words, "the user", greetings
  and acknowledgements ("ok", "yes", "да", "好的") are not content words, nor
  are the ISO dates and times the model writes. A fact with no content words
  is never `user_stated`;
- that share is greater than any other source's. Every source counts all
  the fact words it says. The one exception is an uncited assistant turn that
  only repeats what the owner said first and adds no fact word of its own: it
  is an echo. Guests and relayed spans are never echoes. A tie is not the
  user's;
- no fact word is said by a guest or a relayed span, anywhere in the window
  or its context, while missing from the cited own text. "I am moving to
  Berlin" beside a pasted "I am quitting my job" never makes "moving and
  quitting" the operator's;
- every number and name of the fact is somewhere in the owner's own text,
  and no word of it that another source says (the assistant, a guest, a
  span) is missing from the owner's. Words are matched case-folded, in any
  script, by stem and five-letter prefix ("diabetes" meets "diabetic"), and a
  number by its digits whatever its spelling ("three", "3", "third", "3rd",
  "500mg"). There is no length floor, and the fact's first word counts: "Rex"
  or "rex" from "Is your dog called Rex?", "adhd", "prep" and "keto" all
  disqualify. An inferred year must agree with the date of the cited
  owner turn. For example, "last month" in January 2026 supports December
  2025. For plans, a named month can supply the next occurrence.
  The English season rule assumes the Northern Hemisphere. Spring ends in
  May, summer in August and autumn in November. A season that has ended
  rolls into next year. Winter crosses New Year and supplies no inferred
  year. A bare season in a recollection also supplies no year. Dates given
  by a different speaker stay untrusted.
- when a guest's turn or a relayed span is anywhere in the window or its
  context, the check is strict. Every specific word of the fact (any word
  outside a list of the model's paraphrase words) must be in the cited own
  text, and every clause of the fact must be carried by an own clause. "I
  take vitamins" beside a guest's "He's on warfarin" never carries "takes
  vitamins and blood thinners";
- the owner's clause that carries the fact best asserts it. It is not a
  question ("Do I have diabetes?") and not someone else's account ("Bob says",
  "they say", "my doctor suspects", "people assume", "Bob keeps saying",
  "according to"). An account covers the next sentence too when it goes on
  with "he", "she" or "they" ("Bob says a lot of things. He is vegan."), and
  is judged per clause: "I work at Acme, my manager said we ship in June"
  still states "works at Acme". It is not a wish, doubt or condition ("I
  wish", "if I had") unless the fact hedges too; "if I'm honest" and "I would
  say" are not hedges. It is negated exactly when the fact is. Negation
  includes "stopped", "gave up", "no longer", "used to", "off <it> since",
  "anything but", "hardly", and "not" in German, French, Italian, Spanish,
  Russian and Chinese. "Gave up" and "stopped" are compared by the negation
  check, not as words. A reply particle opening it ("No, I stopped that in
  spring") is not a negation. Clauses split at commas, "but", and " - ";
  first-person "and I" / "and we" clauses also scope negation per sub-clause
  while carrying any leading report or condition across the conjunction.
  When two preferences are combined, the negation must stay with the
  preference it describes, even if the order changes.

Otherwise the fact takes the lowest label the evidence points to. It is
`external` when a cited turn is a guest's, its quote lies in a span, a cited
owner turn relays someone else's words, or another person's words carry it at
least as well as the assistant's. Otherwise the parser uses the lower
`agent_generated` label. This label covers two cases.

- A claim attributed to the assistant needs a cited assistant turn that
  says more than a bare acknowledgement.
- A claim attributed to the user can fall short of `user_stated` even
  when the owner made a statement. For example, the owner may confirm a
  question from the preceding window or the model may translate the
  answer. To keep such a claim at lower trust, every citation must point
  to a user turn in the new window and the owner's words must include a
  statement. A greeting or acknowledgement beside a question can leave
  no statement to support the claim. When the question and proposed
  answer share content words, the writer skips a claim made entirely of
  words from the question. It checks specific details against the cited
  turns, and names and numbers against the statements alone. A retained
  claim has no owner subject link.

A greeting or thanks alone cannot supply evidence for a new claim.
The writer recognizes a small set of common English courtesies using the
whole cited turn. Quoting the greeting exactly gives it no extra weight.
A statement in the same turn can still support a fact. A short answer
such as "yes" can confirm something said earlier. One exception matters
for forgetting. If a reply cites only "yes" and a number, date or time
comes solely from a separate question, the writer skips that claim.
It would otherwise keep the value even after the question was withdrawn.

If neither condition holds, the writer skips the claim and continues with
the others. A question alone cannot establish its answer. This relies on
the existing clause parser, which recognizes questions by punctuation,
and does not verify that a paraphrase is accurate.

| What the owner wrote | Fact | Origin |
|---|---|---|
| "I really prefer dark roast coffee" | prefers dark roast coffee | `user_stated` |
| "Yes." to "Do you live in Lakeside?" | lives in Lakeside | `agent_generated` |
| "Ok, thanks" after "you probably have diabetes" | has diabetes | `agent_generated` |
| "Ok, thanks" after a guest's "I'm vegan" | is vegan | `external` |
| "What should I reply?" below a pasted email | anything from the email | `external` |

So the model's speaker, quote and citations can only ever lower trust. A
quote, citation or speaker cannot make a fact `user_stated` when the owner's
words do not carry it.

The cost is that some genuine statements fall to a lower label. An answer that
only repeats the question's word ("Mornings, definitely" to "Mornings or
evenings?", "Yes, I live in Lakeside" to "Do you live in Lakeside?") is a
tie. A fact paraphrased in other words ("purchased a bicycle" for "bought a
road bike") is carried by none of the owner's words. A fact written in
English from a conversation in another language is carried by none either.
A fact naming what the owner only pointed at ("the keto diet" for "I stopped
that", "the Sony a6400" for "the Sony") takes the assistant's word, and the
owner's own sentence in a turn that also quotes or pastes anything is never
`user_stated`.

Webchat records `sender_is_service` on new turns from a service, including
plan requests and approvals, deep runs and interrupted deliveries. These
turns count as someone else's words, even in the main session. The chat
history page and JSON export hide the marker and sender IDs. In a room,
new messages and plan requests show a human author's name. A service has
no display author. Earlier turns keep their original attribution data.

Who wrote a user turn is taken from what the turn records, never assumed.
Telegram stores each turn's sender id (`sender_telegram_id`) and webchat the
authenticated member (`sender_user_id`). A turn is the owner's when its sender
is a private chat's own person (`telegram:{id}`, sender `{id}`), the operator in
a main session whose default chat is a direct chat, a member who is the owner
(the scope's member, or linked to the scope's person), or any member in a main
session with one sender by construction (direct default chat, per-user
sessions on). A turn with no sender recorded is the owner's only in a member's
own session (`agent:{agent}:user:{uid}`). Every other user turn is labelled
with its author's name, or as another person, and its facts are external.
A fact drawn only from one named guest's turns is written about the guest: the
model's "The user is vegan" for Dana's "I'm vegan" becomes "Dana is vegan".
When the guest has no recorded name (a group-chat turn, someone else in the
operator's chat), or several guests are cited, the fact is kept as external
and written about "Another person in the chat". One that still says "the
user" anywhere else is dropped, since it would read as the owner's. The prompt's own example fact
("The user prefers dark roast coffee") is dropped unless a cited turn says it.

**Values in corrections.** Sometimes a new fact cites only the correction
but repeats a number from an earlier message. The parser can keep the
current sentence when it trusts the speaker and the message contains
that exact sentence. A statement such as "My age is now 42" still goes
through the usual conflict checks. If the parser cannot isolate the
supported sentence, the writer skips the mixed claim. When it keeps a
shorter statement, it drops the combined claim's links. It can keep a
date and time given separately in the quoted sentence. It drops
unsupported times and extra seconds.

A short quote can be just part of the evidence. The user can give
a flight time in one sentence and the seat in the next. A reply that
repeats the seat should leave both details intact. If a number also
appeared earlier, a sentence about another subject cannot confirm it
by matching digits alone. This comparison uses words and values.
It cannot resolve every ambiguous reference. A bulleted or numbered
list can support a recommendation count when the fact names details
from each item. Indented bullets describe the outer item above them.
Only the outer items count. The assistant remains the source of that fact.

A later reply can expand a weekday such as "Fri." into a calendar date.
If the user wrote "Fri., May 7", the date must match May 7. An explicit
year must also match. A currency amount such as "$2500" beside a date
does not supply a year.

The parser compares numbers, ISO dates and clock times in the turns
supplied for extraction. For this comparison, `3pm`, `3:00 PM` and
`15:00` denote the same time, and `2,500` matches `2500`. The original
quote stays intact. It checks mentions, relations and event times
even when the sentence contains only the new value. A later message
can independently confirm an earlier value. The date checks below
still apply. Existing facts are unchanged.

**Relayed spans** (`relayed_spans`) mark someone else's words inside an
owner turn. The scanner splits the turn into lines once. It keeps the line
endings so quoted replies and code blocks use offsets in the original text,
even when a transcript mixes line endings. If the boundary is uncertain, the scanner fails closed:

- a `>` line, even with invisible spaces, a full-width `＞` or `&gt;` before
  it. The line after it is not part of the span: "> question" followed by the
  owner's answer is how replies are written;
- a quotation in any common mark: double, single, guillemets, „“, 「」 or
  backticks. It counts at six words or more, or at any length after a
  reporting verb ("Bob texted \"..."). A double-marked one runs from the
  turn's first mark to its last; an unclosed one runs to the end;
- a fenced code block;
- from a `From:` header to the end: plain, bold, or as `Von:`, `De:` and the
  like. Two other header lines also mark the rest of the turn;
- from a forwarded or original-message line, a rule of eight or more `_`,
  `-`, `=` or `*`, or a `Fwd:` line, to the end;
- after a lead-in, to the end of the turn. A lead-in is one of:
  - "here's an email I got", with or without a colon;
  - a reporting verb and a colon ("my wife wrote:", "Bob texted me:", "she
    said:", "She goes:"), whoever the line starts with;
  - a mail reply's "On ... Bob wrote:";
  - "Email from Bob:", "Bob's email:", "HR sent me this:", "Got this from
    HR:";
  - a request about it ("Summarise this:", "Fix this:", "Review this:",
    "Improve this:", "Look at this:", "Thoughts on this:", "Help me reply to
    this:", "Draft a reply to this:", "What does this mean:", "What do you
    think of this?");
  - where it came from: "From the landlord:", "Per HR:", "Copied from
    Slack:", "WhatsApp from Bob:", "In the group chat:", "Their words:",
    "Verbatim:", "Bob keeps saying:";
  - "See below:", "FYI:", "Quote:";
  - a line naming a sender with nothing after it, when text follows on the
    next line: "Bob wrote", "From Bob", "Email from Bob", "Bob's email", "My
    wife just texted", "Check out this review", "the letter says";
  - a transcript's speaker label: one to three words in any script and case,
    an emoji or a dash allowed ("Bob:", "Dr. Lee:", "my wife:", "Олег:",
    "Mom 😊:", "Bob —"). It counts only with a timestamp ("[10:32] Bob:"), a
    label repeated in the turn, or first-person text after it, so the
    owner's own notes ("Allergies: penicillin", "Diet: vegan", "Budget: 2000
    euros") stay theirs. Labels people put before their own words
    ("Update:", "Note:", "PS:", "Pros:", "Correction:") never count.

  A reporting verb and a colon count anywhere in a line, however long. "I
  said:" and "Like I said:" are not lead-ins, nor is any line in the owner's
  own voice. Where a paste stops cannot be told, so the owner's own sentence
  after one is `external` too;
- a turn that ends with a lead-in closed by a colon or a dash relays the
  owner's next turn. After an owner turn that ends inside relayed text, the
  owner's next turn is relayed as well, unless both carry a time and they
  are more than ten seconds apart: a missing time, times that cannot be
  compared, an assistant reply or a guest's turn between do not close the
  paste.

Not caught, and so read as the owner's own words when the words otherwise
qualify:

- a paste with no marker at all (a signature like "-- Bob" is not one);
- a lead-in this list does not name, a colonless one with the pasted text on
  the same line ("Email from Bob I am moving..."), or one that has fallen
  out of the window's context;
- a paste whose first chunk has fallen out of the context, and a forward
  split into messages more than ten seconds apart;
- a line continuing a `>` quote without its own `>`;
- a quotation shorter than six words with no reporting verb.

**What `user_stated` means, and what it does not.** It means the operator's
own typed words carry the fact's wording: the words are theirs, asserted,
and not in a turn that relays anyone else's. It does not mean the fact is
true, or even that it is about the operator. The check reads words, not
meaning, and does not detect:

- an unmarked paste, an unrecognised lead-in, or a paste whose first chunk
  left the context (above);
- a subject swap: "My wife is pregnant" written up as "The user is
  pregnant", "Bob is vegan" as "The user is vegan";
- a hedge, report, wish or past state it does not list: "I want to move",
  "I almost bought", "I'd love to own", "When I was a kid I lived in",
  "Apparently I have", "I wonder whether";
- a question without a question mark ("do i have diabetes");
- a negation it does not list, or in a language it does not list
  ("住んでいません"), a double negation, and sarcasm;
- a word the model invents that no source says ("blood thinners" for "I
  take vitamins" with no guest or paste nearby).

Someone else's words can still become `user_stated` in five ways:

- text the operator pasted with nothing to mark it, an unrecognised lead-in,
  or a paste whose first chunk left the context (the first item above);
- a single speaker label followed by a greeting rather than first-person
  text: `Bob: Hi Alice, I am moving to Berlin` reads as the operator's own,
  while `Bob: I am moving`, a repeated label and a timestamped label are
  all read as relayed;
- a paraphrase, in everyday words only, of a guest's or a paste's claim in
  another turn, joined to a fact the operator did state ("moving to Berlin
  soon and leaving work" when only the guest said they were quitting). The
  claims reachable this way are limited to common words such as leaving,
  moving, buying, selling, owning and visiting;
- a paraphrase of what the assistant relayed from an email or a tool
  result, joined to a fact the operator did state. The stricter reading
  that applies near a guest or a paste does not apply near an assistant
  turn;
- the operator vaguely echoing the assistant's own summary ("moving,
  leaving... who knows"): the words are the operator's, the claim is the
  assistant's.

The first needs the operator to paste the text themselves. The others need
the extraction model to merge the outside claim into a fact that cites the
operator's turn. Every remaining item in the list above is an error of
extraction accuracy on the operator's own words, not of attribution: the
words are theirs, and the fact misreads them. The extraction benchmark
measures how often both happen (`user_stated` precision in EXTRACTION.md).

A model check that the owner's words assert the fact was tried and not
shipped: on the local model it did not pass its validation (see
EXTRACTION.md).

The scan reads each line once, and reads at most 240 characters of a line
for a lead-in or a header.

**Dates.** The computed date only corrects the model's, and only with high
confidence (`robothor/memory/relative_dates.py`). The model must have
returned a date and the phrase it dated from. That phrase, read in its own
clause of a cited turn and counted from that turn's local day, must name
exactly one day. The phrase must also be the only time its sentence names:
"in 2 weeks from Monday", "On Monday ... two days ago" and "yesterday, or was
it Monday" all leave the model's date. It is never recounted when it:

- lies in a relayed span;
- sits in reported speech;
- is in a turn that writes another date out, or that takes a date back
  ("sorry, I mean");
- is a word like "tonight" said before 05:00.

An exact count corrects the model by up to 31 days, when the fact's own
quoted words are in the same statement. A "last <weekday>" corrects only a
date within three days. A corrected date-time keeps its time. A date a cited
turn writes out itself always stands.

The model's event time is dropped in two cases:

- **It is only the day a cited turn was said, and no cited turn names that
  day.** Naming it means a word putting the event on it ("today", "this
  morning", "at 3pm", "just", "later", "lunchtime"), the date written out, or
  a count to it. A cue dating another day ("last night", "in May") does not
  keep it. A turn that does not read as English keeps it: one with a letter
  outside ASCII, or a common function word of another language.
- **Its phrase is a season, a quarter, a year, a month or a week with a word
  before it, or a vague count.** Examples: "in spring", "next month", "a few
  weeks ago". The drop is skipped when a cited turn writes a date out. "A bad
  fall" and "New Year's Eve" are not spans.

The fact text is never changed, with one exception: when a season's date is
dropped, the model's invented day in the text becomes the owner's own phrase
("moving on 2026-09-22" becomes "moving this fall"), and only when a cited
owner turn says that phrase. "Last <weekday>" is the most recent such day
before the turn's. Named: yesterday, today, tomorrow, the day before or
after, N days or weeks ago, last <weekday>, and "in N days or weeks" only
when the clause points forward. Not named: vague spans, "next/this
<weekday>", durations, quotations and titles.

**Who it belongs to.** A conversation's facts take its own scope (see
[Write path](#write-path)). A fact the owner said about themselves is anchored
to the owner:

- the conversation's CRM person (its recorded person, or the operator for the
  main session, found with `get_owner_person`): a `the user` mention resolved
  by strong key to that person's node, and `metadata.subject = {"kind":
  "person", "person_id": …}`. The write path honours such an anchor only for
  the person who owns the write's scope;
- no person known (a member's own webchat session, an unrecognised sender):
  `metadata.subject` is a placeholder, `kind: "conversation_participant"`, with
  the conversation and its owner id. No node is made, and no one is looked up by
  name.

A conversation with no owner at all is `("user", None)` for its segments,
readable by no one; its facts get `scope_id = "conversation:{session_key}"`,
which no reader holds. When the conversation's owner becomes known (the CRM
stamps the person after the first exchange, say), the next run moves those
facts to the owner's scope, hash and person in one transaction, anchors the
ones about the speaker, and retires a copy the owner already holds.
Conversation turns no longer feed the Knowledge Vault, which has no owner
scope. A private fact's name that resolves to no node is recorded only on the
fact, not in `memory_mentions` or `memory_resolution_decisions` (neither has an
owner scope); a private write's decisions carry its scope in `evidence.scope`.

**Link to the turns.** Every fact's `metadata.source` is `{"kind":
"conversation", "ref": <session key>, "start_ref", "end_ref", "turn_refs",
"mentioned_at"}`: the chat message ids it came from, in the same id space as
`memory_segments.start_ref`/`end_ref`. `source_content` is a reference
(`conversation:<session key>#<first>-<last>`), never the turns' text. The chat
TTL keeps a turn a fact's `source_content` quotes, so these turns are now
pruned after 90 days like any other and a fact older than that links to turns
that are gone. No migration.

**Backfill of older facts (operator-run).** Facts the previous ingest wrote
from one-to-one conversations are still `shared`. `python -m
robothor.memory.conversation_backfill --tenant <id>` reports, changing
nothing, which of them it would move and to whose scope, which it leaves shared
(rooms, conversations with no known owner, sessions that are gone), and the
duplicates, edges and nodes it would remove, for the whole tenant; `--apply`
does it. One run works through every batch: the dry run in one transaction it
rolls back (so it can be repeated), `--apply` committing batch by batch and
resuming where an interrupted run stopped (`--batch`, `--restart`). Copies that meet in one scope with the same
text keep the oldest. A row consolidation built from moved facts moves with
them when all its members sit in one owner's scope (followed through
consolidations of consolidations); one with mixed members stays shared and is
counted once (`consolidated_left_shared`). Only rows consolidation wrote are
followed, never an operator-confirmed one: a fact that merely superseded a
moved one (a later update from any source, an operator's overrule) is an
independent fact and keeps its own scope. Each moved fact leaves the shared graph as a private
write never enters it: its evidence rows go and its relations are kept on it
(`metadata.graph_pending_relations`), an edge left with no evidence is deleted,
and a node nothing else names (not CRM-linked, no contact identifier, no edge,
no mention from any other fact of any owner, no active shared fact naming it in
its `entities` column) is removed with these facts' mentions of it and its
decisions. Nodes kept because another fact still names them are counted
(`nodes_kept_by_other_facts`, `nodes_kept_by_entities`). Nothing runs it
automatically.

**Cost.** Counted from the prompts (input tokens at four characters a token,
user turns of about 200 characters and assistant turns of about 600): before,
from the second exchange on, every exchange made two calls (one per speaker),
each over the trailing 20 messages, and an answer with no facts was asked again
up to three times. Now each exchange makes one call over its own turns and up to
four earlier ones, and an empty answer is final. A follow-up run makes a call
only for turns no earlier run extracted.

| Exchanges | Calls before | Input tokens before | Calls now | Input tokens now |
|---|---|---|---|---|
| 1 | 0 (skipped) | 0 | 1 | ~960 |
| 2 | 2 | ~1,700 | 2 | ~2,200 |
| 10 | 18 | ~29,800 | 10 | ~13,600 |
| 40 | 78 | ~177,600 | 40 | ~56,500 |

**How accurate it is.** `robothor memory-eval --extraction` runs this
extraction on labelled generic conversations (58 dev and 32 held-out) and
scores it with the memory eval's judge, validated on every run
([EXTRACTION.md](benchmarks/memory/EXTRACTION.md)). On a local `qwen3:8b`,
on the dev conversations:

* recall 97.1%, and the precision of `user_stated` facts 97.5%;
* no third-party fact stored as the operator's own, and no guest's claim
  written as the user;
* trust label 81.9%. About one in four genuine statements of the operator's
  is stored with a lower label: that is the cost of only the operator's own
  words making a fact theirs;
* dates right on 96.2% of dated facts, and 91.0% of undated facts left
  undated (100% and 100% on ten held-out date conversations written before
  the last date change).

`--baseline docs/benchmarks/memory/conversation-facts-baseline.yaml` compares a
run against these recorded numbers and exits 2 when a metric regressed beyond
the spread of the recorded runs. That is the check a later change to the
extraction must pass. The thresholds in the same file are proposed and only
reported.

### Who can read a fact

A fact has an owner, `memory_facts.scope_kind` / `scope_id`, written by the
write path: `shared` (everyone in the tenant), or private to one person
(`user`, `person:{crm id}`), one member (`user`, `user:{uid}`) or one agent
(`agent`, `agent:{id}`). The ids are the ones `segments.conversation_scope`
gives a conversation's owner.

One rule decides who reads it, in `robothor/memory/visibility.py`: a reader
sees shared facts and the facts owned by one of their own ids. A reader with
no ids sees shared facts only. The reader is the one conversation segments
use: the person the run serves (`ToolContext.private_reader`, see above),
never the run's identity alone. A restricted data scope only narrows it.

The callers pass a person and a member id today, never an agent id, so a fact
scoped to an agent is read by no caller yet: the rule fails closed.

It is applied in every reader that returns fact text:

- `search_facts`: the vector, keyword and one-hop expansion legs. The graph
  walk (`memory_activate`) reads as one id, the person's, else the member's
  (`visibility.graph_reader`); a bare person id is read as `person:{id}`.
- `entities.get_all_about` and warm-up's name-matched lines (migration
  `crm/migrations/191_memory_fact_scope_readers.sql` gives
  `entity_facts_for_candidates` the shared-only rule, same signature).
- Everything derived for every reader reads shared facts only: insight
  discovery, episodes, preferences, the working context, intents, gap
  analysis, the memory projection, `crm.dal.get_person_memory`, and the
  nightly relation inference (`entities.find_cooccurring_entity_pairs` and
  the fact text `lifecycle.infer_entity_relationships` prompts with), whose
  edges every reader sees.
- De-churn (`robothor/memory/dechurn.py`) compares near-duplicates within one
  owner scope, so a private fact never deactivates a shared one.

Not filtered: the bridge's admin fact list (`/facts` in
`crm/bridge/routers/memory_facts.py`), browse and search alike. It is the
tenant admin's view of what the tenant holds and the place a fact is forgotten
from, so it shows private facts too. Its search calls
`search_facts(..., admin_erasure_view=True)`: a keyword-only switch, off by
default, that drops the owner rule from the fact legs and skips the graph leg.
Only that route, behind `require_tenant_admin`, passes it; no agent tool, MCP
tool or tool argument reaches it, which
`robothor/memory/tests/test_erasure_view_reach.py` checks. Forget acts on a
private fact like any other.

### Associative recall

When an agent works on a person, company or task, what is connected to it
comes to mind without being asked. `robothor/memory/activation.py` links text to
the entities it names and spreads activation from them over the graph; the
walk itself is the database function `memory_activate` (migration
`crm/migrations/*_memory_graph_activation.sql`).

#### Is the graph leg on?

No, not in recall and not in warm-up, unless a caller asks:
`search_facts(include_graph=True)`, `_build_entity_context(include_graph=True)`.
`robothor.memory.facts.GRAPH_LEG_DEFAULT` and
`robothor.engine.warmup.WARMUP_GRAPH_DEFAULT` are `False`.

Why, in short: retrieval now holds on both splits and answers improve with
both answer models on both splits, but with the default small answer model
(`qwen3:8b`) on the dev split the cross-tenant stratum (people whose name also
exists in another tenant) loses 4 of 40 answers and gains none (p = 0.125).
The no-regression rule blocks any stratum worse at p < 0.20. The four are
"where is X based" questions answered with a related entity's city: the
graph adds, say, the person's employer's headquarters, and the model takes
it for the person's. The held-out split and the larger answer model
(`qwen3:32b`) do not show it, but those do not lift the rule.

All results below are from the memory evaluation's synthetic world (seed 1,
full size), the leg off against on, paired per case (McNemar's exact test).
`multi_hop_paraphrase` asks the multi-hop questions reworded so they share no
content word with their facts except the names
([World](benchmarks/memory/WORLD.md)); it decides, since the original
multi-hop questions share their one rare word with the fact.

**Retrieval, with the graph's rows following the head**, for a top-5 search,
counted two ways: hits within the first five rows returned, and hits within
every row returned (the head plus up to two graph rows). In every case the
head was the leg-off result (dev: all 929; held-out: all but 1 of 916, whose
last row differed). The leg-off search returns fewer than five rows in about
a quarter of cases (near-duplicates removed), and there a graph row comes
within the first five.

| Stratum | Dev off | Dev on, first 5 | Dev on, all rows | Held-out off | Held-out on, first 5 | Held-out on, all rows |
| --- | --- | --- | --- | --- | --- | --- |
| multi-hop, reworded | 21 / 126 | 33 (12 / 0) | 61 (40 / 0) | 19 / 114 | 27 (8 / 0) | 60 (41 / 0) |
| multi-hop | 20 / 126 | 34 (14 / 0) | 66 (46 / 0) | 21 / 114 | 30 (9 / 0) | 69 (48 / 0) |
| point in time | 73 / 126 | 73 | 73 | 59 / 114 | 59 | 59 |
| cross-tenant | 64 / 79 | 64 | 69 (5 / 0) | 79 / 89 | 79 | 82 (3 / 0) |
| entity confusion | 105 / 117 | 105 | 106 (1 / 0) | 107 / 123 | 107 | 109 (2 / 0) |
| raw detail, long tenure, knowledge update | — | level | level | — | level | level |
| all | 537 / 929 | 563 (26 / 0) | 629 (92 / 0) | 520 / 916 | 537 (17 / 0) | 614 (94 / 0) |

No stratum is worse in either view on either split (better / worse in
brackets); top 10 is the same. Before the graph's rows followed the head, a
reserved graph row could push the right fact out of a five-row result: on the
held-out split point in time fell from 59 to 53 (0 / 6, p = 0.03). Retrieval
latency per top-5 search: p50 378 ms on against 339 ms off on dev, p95 424
against 379 ms (the question without its names is embedded once more).

**Answer and judge**: 40 cases per stratum, 2,048-token budget, judge
`qwen3:8b` (validation re-run each time: wrong answers marked wrong 100%,
right answers right 99.6%), the leg on against off. The held-out split had
been seen before these runs, so it is a regression check, with no tuning
after it.

| Answer model, split | Off | On | Better / worse | Reworded multi-hop | Cross-tenant | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `qwen3:8b`, dev | 172 / 360 | 202 | 35 / 5 (p < 0.001) | 1 to 14 (13 / 0) | 31 to 27 (0 / 4, p = 0.125) | **blocked** |
| `qwen3:8b`, held-out | 168 / 360 | 194 | 29 / 3 (p < 0.001) | 3 to 14 (11 / 0) | 30 to 30 (1 / 1) | passes |
| `qwen3:32b`, dev | 154 / 360 | 187 | 36 / 3 (p < 0.001) | 1 to 15 (14 / 0) | 29 to 28 (1 / 2) | passes |
| `qwen3:32b`, held-out | 156 / 360 | 182 | 33 / 7 (p < 0.001) | 1 to 15 (15 / 1) | 28 to 28 (1 / 1) | passes |

Production agents answer with models far stronger than the local 8B one, so
the 32b runs are the closer stand-in; they are reported beside the 8B runs,
not instead of them. Even with `qwen3:32b`, two dev "where is X based"
questions are answered with a related entity's city.

Earlier designs that failed: ranking each reached entity's facts by
importance (multi-hop 21 against 20, raw detail 26 against 43); ranking them
by full-text match, which looked strong on the original questions only
because those share their one rare word with the fact and returned none of
the answers to the reworded ones; and keeping the graph's places only when
the head's evidence about the named person was weak, which removed the four
losses but also most of the gain (the reranker rates the first-hop fact
about the named person as highly for a multi-step question as for a direct
one). Labelling every graph-only row with its relation path did not change
the four losses and did not hurt.

#### What the graph leg returns

The walk (below) is unchanged; what changed is which of the reached facts come
back and how they rank (`activation.activate_for_question`, the database
function `memory_activate_for_question`, migration
`crm/migrations/*_memory_graph_question_relevance.sql`):

- **Relevance is what the question means, without its names.** "Where is
  Alice Smith's employer based?" is about an employer and a place; with the
  name left in, every fact naming Alice Smith would look most relevant and
  the employer's address never would. The names, aliases, e-mail addresses
  and handles that linked the question's seeds are removed
  (`question_without_names`), what is left is embedded once (the query
  instruction included, inside the leg's 250 ms budget), and each reached
  fact is ranked by the cosine similarity of its own embedding to it. A
  reworded question needs no word in common with the fact: "based" finds
  "is headquartered in".
- **A similarity floor.** Only reached facts at or above
  `GRAPH_MIN_SIMILARITY` (0.35, cosine) are returned; the neighbours of a
  reached entity that answer nothing are left out.
- **Nothing asked, nothing returned.** A question with no word left once
  its names are removed ("Alice Smith", "Who is Alice Smith?"), or a search
  whose embedding failed, gets no graph rows at all.
- **The named entity's own facts are left to the other legs.** A fact that
  mentions an entity the question names is found by the dense and keyword
  legs; the graph returns what they cannot.
- **Score.** Each entity keeps its `FACTS_PER_ENTITY` most similar facts; a
  fact scores `(activation / strongest activation) ** 0.25 * similarity`,
  carried as `leg_scores["graph"]`, and its similarity as `graph_relevance`.
  Every row carries the columns of any fact row (`confidence`,
  `source_type`, `metadata`, `superseded_by`, `utility`), so consumers that
  format rows by key read a graph row like any other.
- **After the head, not in it.** The leg has no weight in fusion; its two
  best rows by that score follow the ranked head and never replace a head
  row (a best row the head already holds counts as one of them).
- **Labelled as related.** Every surface that shows recall rows to a model
  (the engine's `search_memory` tool on both its paths, direct and the RIP 15
  router, which carries each row's `leg_ranks` for it; MCP; deep reason; the
  memory evaluation's context) formats them with `recall.row_text`: a row only the
  graph found reads `Related via Alice Smith → Example Co: <fact>`, from the
  walk's own path (every node of it visible to the reader); a row another leg
  also found keeps its text.
- **Seed linking is bounded.** It reads at most the first 20,000 characters
  of a text, and the e-mail pattern is linear.

Tenant, reader, person scope and trust are enforced inside the function
exactly as in the walk, for every fact it returns
(`robothor/memory/tests/test_graph_question_relevance.py`: another tenant's,
another reader's private and another person's facts and inactive facts never
surface however close they are, the function refuses a session scoped to
another tenant itself, and trusted mode never returns external content).

**It needs mentions.** The walk reads which entities a fact is about from
`memory_mentions`, and nothing writes that table yet: existing memory links
facts to entities only by name. Until mentions are written, the graph leg
returns nothing. `search_facts` with `expand_entities=True` (the
`search_memory` tool's default) runs the one-hop `entity_expansion` leg: facts
about entities related, through `memory_relations`, to the entities its top
hits name. With the graph leg on, the expansion runs only when it returned
nothing; it keeps one reserved place.

**Seeds.** `seeds_from_text` links text to entities without a model call: exact
full names and aliases, case-insensitively, and e-mail addresses or @handles
matched against `contact_identifiers`. A single token never resolves on its
own, so a first name alone seeds nothing. Warm-up takes its phrases from the
name candidates its name-matching step already finds (runs of two or more
adjacent ones), and also seeds the sender's own entity (the entity whose
`crm_person_id` is the sender's CRM person). `search_facts` also seeds the
entities that its top hits mention (`memory_mentions`), counting only hits the
reader may see.

**The walk.** A bounded, forward-push approximation of Personalized PageRank.
Each seed starts with its weight divided by the square root of one plus its
visible degree. Each hop, every frontier node passes a damped share of its
activation along at most `FANOUT` of its strongest edges (by `weight`, then
recency), split by edge weight over all of its visible, eligible edges. Edges
are followed in both directions. At most `MAX_HOPS` hops (2 by default; the
function never walks more than 3, whatever it is asked). Each hop is one
set-based query over the active-edge indexes. A fact's graph score is the
activation of the entities it mentions; each fact carries its hop distance and
the path of entity names that reached it, so an agent can see why it was
recalled. The constants at the top of `activation.py` are starting values for
the evaluation to tune. In a search, which of the reached facts come back and
in what order is decided by the question (see
[What the graph leg returns](#what-the-graph-leg-returns)); warm-up ranks them
by activation.

**Visibility.** The walk crosses an edge only when at least one of its
supporting facts is visible to the reader: active, in the tenant, and shared or
user-scoped to the reader (`scope_kind = 'user'` and `scope_id` the reader's
person id; a row private to an agent is never a person's, whatever its id). Only those edges count toward a node's degree and weight,
so a path through evidence the reader cannot see changes no score. The
"own data + shared" person scope applies on top. The facts returned for an
entity obey the same rule. With no known reader, only shared evidence counts.
An edge's evidence is `memory_relation_evidence` together with the older
`memory_relations.fact_id` column.

**Trust.** Automatic recall (warm-up) runs trusted-only: an edge counts only
when a supporting fact is `operator_confirmed`, `user_stated` or `crm`, an
edge whose own origin is `inferred` or `external` is never followed, and only
facts of those origins are returned. A fact with no origin counts as
agent-generated, so it is not trusted. **Every fact written before origins
existed has none, so on existing data trusted-only activation finds nothing and
warm-up uses its name-matching context instead.** A deliberate search
(`search_facts`, the `search_memory` tool) walks every origin and labels each
row with its `origin` and the path that reached it (`origin` and `via` in the
tool's results).

**Hub control.** The operator's own entities (those linked to the CRM person
`get_owner_person` returns, resolved inside the walk) are never seeds and never
transit nodes. If that lookup fails, nothing is walked and a warning is logged:
the operator's node is usually the largest hub. Seeds are weighted by inverse degree,
and fan-out is capped, so a node linked to everything cannot flood the result.

**Tenancy.** `memory_activate` is `SECURITY DEFINER`, like the warm-up's entity
recall function, so the planner can use its indexes under row-level security.
It filters every table by the tenant passed to it: both ends of an edge, the
edge, its evidence, the facts, the mentions. A session scoped to another tenant
gets nothing.

**Warm-up.** The entity context section starts with connected context from
trusted-only activation, then fills the rest of its character cap with the
name-matched facts as before, each fact once. Activation has a hard budget
(`GRAPH_WARMUP_BUDGET_SECONDS` in `robothor/engine/warmup.py`, 150 ms to
start), enforced by Postgres: before its first statement, the walk's own
connection gets a `statement_timeout` of the time left, reset before the
connection goes back to the pool, so the seed lookup and the walk stop at the
budget and nothing ever cancels a query from outside. On a timeout, an error or an empty result the section is
exactly the name-matched one. There is no model
call and no reranker. The name-matched facts are not filtered by origin.

What a turn pays: a message with no two adjacent name candidates, no e-mail
address or @handle and no known sender makes no extra query and no thread
hand-off. Otherwise one read-only connection arms the time limit, runs the
seed lookup and resets the limit (three statements); when a seed is found the
operator lookup and the walk run in between (five, or six when no owner row is
linked and the `owner.yaml` fallback runs).

The search path writes nothing. Rows found only by the graph are not logged as
fact access.

## Replaying real questions before a change goes live

A change to recall reaches agents only by a code change at its gate; until
then `genus memory-replay` shows what it would do to the questions a tenant
really asked. It runs each question through two recall configurations and
reports, per question, what each returned (rank, kind, an excerpt, the legs
that found it, relevance), the overlap of the two result sets (Jaccard on row
identity), the rows only one side found, the rows that moved, the retrieval
latency and the estimated context tokens of each side, then a summary: mean
overlap, how often the top result changed, how often each side returns a
conversation segment, p50/p95 latency per side and the legs of the rows only
the second side found.

```bash
genus memory-replay --tenant <tenant> --from-runs --since 7d
genus memory-replay --tenant <tenant> --from-chat --sample --seed 3 --limit 40
genus memory-replay --tenant <tenant> --questions questions.txt --as-person <crm-person-id> \
    --compare new+graph,new-segments --json --out replay.json --redact
```

**Questions.** `--from-runs` replays the `query` of every `search_memory` tool
call the engine persisted (`agent_run_steps.tool_input`, direct or wrapped in
`tool_call`), with the call's own `limit`. A question never reads more than
its run could: it is read as a person only when the run record shows the run
served that person in their own one-to-one webchat conversation (a webchat
turn or plan step in their own session, or the operator's main session).
Every other run (scheduled, hook, event, manual, workflow,
sub-agent, workspace, channel) is replayed with no reader, shared rows only,
whoever it ran as; the run's linked person alone is not enough. The rule is
the engine's own (`private_reader_for_run` in
`robothor/engine/private_recall.py`), applied to the run record. A Telegram
direct-message question is replayed with shared rows only: the run record
does not show whether the live identity itself carried the person, which may
instead come from a chat-id lookup when the live call had no private reader.
`--from-chat` uses recent user turns as stand-in questions, each read as the
owner of its conversation (the rule segments are stored under); a turn whose
conversation has no known owner is skipped and counted, never replayed as an
unscoped reader. `--questions FILE` reads one question per line, as
`--as-person` / `--as-user` or as no reader (shared rows only). Automatic
warm-up recall and searches made outside a tool call record no query text,
and `fact_access_log` links runs to facts without the question, so neither
can be replayed. `--limit` (default 50) caps the questions; `--sample` takes a
seeded sample instead of the newest, the same for the same `--seed`.

**Configurations.** The presets are `PRESETS` in `robothor/memory/replay.py`,
the one place to add another:

| Preset | Segments | Graph leg |
| --- | --- | --- |
| `today` (recall as main serves it) | off | off |
| `new` (the product default on this tree) | on | `GRAPH_LEG_DEFAULT` |
| `new+graph` | on | on |
| `new-segments` | off | `GRAPH_LEG_DEFAULT` |

All four keep the tool's fan-out (entity expansion, insights, episodes) unless
`MEMORY_NARROW_SEARCH` is set, and all rerank. `--compare A,B` picks two;
the default is `today,new`. The two sides alternate which runs first, so a
warm cache favours neither. Latency is end to end per call: embedding the
question, the legs and the rerank, against the same local model server the
product uses.

**It writes nothing.** The replay calls `search_facts` directly, not the
`search_memory` handler, so no access count, access-log row or utility credit
is written, and no segment is indexed. Every connection it checks out is
inside `robothor.db.connection.read_only_scope`, which sets
`default_transaction_read_only` on the session and clears it before the
connection returns to the pool: a write that slipped in fails with
`ReadOnlySqlTransaction` instead of landing. Only the named tenant is read;
an unknown tenant is refused and there is no default.

**The report is sensitive.** It holds recalled memory and the questions
people asked, so its first line says so. `--redact` replaces every excerpt and
question with its id and length.

## Public long-memory benchmarks

`robothor memory-eval --benchmark longmemeval|locomo` scores the memory
system on the public benchmarks other memory systems publish results for,
with each benchmark's own reader prompt and its own scoring
(`robothor/memory/eval_bench_data.py` reproduces them and names the official
source file of each). The datasets are never committed; download them first:

```bash
scripts/download_memory_benchmarks.sh ~/memory-benchmarks          # LongMemEval (cleaned) + LoCoMo
```

| Benchmark | File | Scoring reproduced |
|---|---|---|
| LongMemEval (MIT) | `longmemeval_s_cleaned.json` (500 questions, ~50 sessions each), `longmemeval_oracle.json` (evidence sessions only) | `src/evaluation/evaluate_qa.py`: a yes/no judge prompt per question type, `_abs` questions judged as abstention, label = "yes" in the reply; `print_qa_metrics.py`: overall, task-averaged and abstention accuracy |
| LoCoMo (data CC BY-NC 4.0) | `locomo10.json` (10 conversations) | `task_eval/evaluation.py`: token F1 per category (multi-hop split on commas, open-domain on `;`); category 5 (adversarial) dropped by default, as published comparisons do; `--include-adversarial` keeps it |

Check the LoCoMo licence before running it: it is non-commercial.

**What a run does.** Each history is written into its own eval tenant
(`memory-eval-bench`, cleaned before and after every history, never any other
tenant) through the product's write path, at the benchmark's clock: chat turns
through `save_exchange`, stamped with the session time, then
`segments.index_conversation`. With `--ingest extract` the conversation's fact
extraction runs too (`ingestion.ingest_content` per role, the other role
read-only, in windows of 20 turns, the benchmark's own number) with the session's date
as the extraction's "today" (`facts.extraction_reference_date`), and every fact
row written is stamped with the session time. Extraction is the slow part (on
the local 8B model, about a minute per session), so `segments` is the default
and every report names the mode. A history's extraction calls run ahead
(`--extract-concurrency` at a time, default 1: a local model server that runs
one request at a time queues the rest past the extraction timeout) into
`--bench-dir` (keyed by the extraction model and the exact
prompt), and the write path, which stays sequential because supersession
depends on order, reads them; re-ingesting the same history under a new code
version pays for no extraction already made. `recall_today` (main's recall: facts only,
reranked head only) reads extracted facts and returns nothing in `segments`
mode; compare it only on an `extract` run. Then each system retrieves at
`--context-tokens` (default: the product's recall cap, 1,000 tokens), the
answer model answers with the benchmark's reader prompt (LongMemEval's, no
chain of thought, session dates shown as `Session Date:` lines), and the
judge scores.

**Ingest once, ask many.** `--bench-dir` caches every context (by benchmark
file, ingest mode, budget, system, question and a context version that covers
everything that decides retrieval: the memory package, `eval_systems.py`,
`robothor/rag/`, the memory flags of the process (`PRODUCT_FLAG_ENV`), and for
the parity cell the `search_memory` handler and the code that builds the tool
message; scoring and report edits keep contexts), every answer (by context, answer model and prompt version) and every
judgement (by answer, judge model and judge version). A second answer model
reuses the contexts without ingesting; a rerun never pays for an answer twice;
`--carry-forward recall_today` reuses that system's contexts from any earlier
code version, so a cell whose code did not change is not re-answered and the
report says it was carried forward. `--progress` makes a run resumable.

**Hosted models.** `--answer-models openai/gpt-5-mini,openai/gpt-4o
--judge-model openai/gpt-4o-2024-08-06` answers with hosted models (one cell
per answer model) through litellm. The key comes from the shared credential
pool (`OPENAI_API_KEY`, then `OPENAI_API_KEY_2` …), as every provider call
takes it, and a key the provider rejects is retired there; the endpoint comes
from `OPENAI_API_BASE`. Neither is written to any file. At most four hosted calls are in flight; rate limits back off. Embedding,
reranking, ingestion and extraction stay local. `--dry-run` ingests and calls
nothing: it prints the questions, the estimated input and output tokens of the
answers and the judge per cell, and the spend at the list prices in
`robothor/memory/eval_hosted.py` (check them before a run); a real run reports
the provider's token counts and their cost.

**Several budgets, several answer models.** `--context-tokens 1000,4000`
with `--answer-models` runs every pair; `--cells 1000:openai/gpt-5-mini,4000:openai/gpt-5-mini`
names the pairs instead. With more than one cell and `--bench-dir`, each
history is ingested once and every system's context is retrieved at every
budget before any cell answers; each cell then ingests nothing.

**Development and held-out halves.** Every report scores two seeded halves of
the benchmark (`--split-seed`, default 885, stratified by question type) as
well as the whole. Diagnose losses on `dev` only (`--half dev`); `held_out` is
never tuned on, so a gain that holds there is not fitted to the questions.

**Reading the result.** Per system: accuracy overall (question-weighted),
task-averaged (the mean of the per-type accuracies, which several published
tables use), per question type, and the abstention questions on their own
(also counted in their type); the context tokens per question (mean and
median), retrieval and answer latency; errors, scored as wrong.

- **Answer-turn evidence** is the share of the turns LongMemEval marks as
  holding the answer (`has_answer`) whose text reached the context the answer
  model actually read, after excerpting and packing; **all answer turns** counts
  the questions where every one did. A turn counts when at least half
  (`TURN_PRESENT_COVERAGE`) of its word 6-grams appear in that text, so case,
  punctuation and role prefixes do not decide it. Abstention questions and
  questions with no labelled turn are not measured.
- **Session evidence** is the share of the question's evidence sessions
  (`answer_session_ids`) with any item in the context. It is kept beside the
  turn number, labelled as session-level: a session present only as an excerpt
  without the answer counts as present here.
- **Losses** split three ways: answer turns absent (retrieval or packing lost
  them, whatever the session count says); answer turns present but the answer
  wrong (the answer step's); and abstention (an unanswerable question answered
  anyway). The session-level split stays in the same row.
- In `extract` mode, an extracted fact can carry the answer in other words, so
  answer-turn evidence (verbatim text) under-counts what such a context
  delivers; read it on `segments` runs, or beside the session number.
- **Reranker state.** Each question records what the reranker did for its
  context (`scored`, `fell_back`, `unavailable`, `not_run`), read from the
  reranker's counters around its retrieval (retrievals run one at a time);
  the report counts them, and a run with any degraded retrieval says so in its
  first lines. Records written before this have none (`unrecorded`).

Before any
question, a LongMemEval judge is checked on planted responses (each reference
answer phrased plainly, another question's answer, a plain "not mentioned",
and a confident answer to an unanswerable question); below 90% on either side
the run stops. The official repository ships no human-labelled judgements, so
agreement with the official judge cannot be measured on its own data.

**Product parity and harness cells.** (LongMemEval only: LoCoMo questions have
no date to run retention as of and their reader prompt is LoCoMo's own, so a
LoCoMo run with `search_memory_tool` is refused before anything runs.) Every
report has a cells table: each
system is **product-parity** or **harness-only**, with every setting where it
differs from the product. `search_memory_tool` is the parity cell: it calls the
`search_memory` tool handler with the query alone (the tool's own limit,
`RECALL_CONTEXT_CHARS` cap and default legs and fan-out), with the eval reader
as the person whose conversation it is (`ctx.private_reader`), after the
product's nightly retention (`segments.cleanup_stale_segments`,
`SEGMENT_RETENTION_DAYS`) has run as of the question's date, and the answer
model reads the tool message an agent session builds from the result
(`AgentSession.record_tool_call`: redacted JSON wrapped as untrusted content),
unchanged. Its retention deletes segments, so it retrieves after every
harness cell of the same history. The parity row still lists what it cannot
exercise (the dispatch gate, an agent's system prompt and offload threshold,
recency scored against the wall clock). The `recall` family stays for
comparability with earlier runs: it calls `search_facts` directly at the
harness budget, a 60-row limit, fan-out off and 36,500-day retention, none of
which the product can produce. The report also records the memory flags of
the process (`MEMORY_NARROW_SEARCH`, `MEMORY_RERANK_*`, `MEMORY_HNSW_*`, RIP 15,
the RIP panic switch and others).

**Bounds.** `evidence_only` hands the answer model only the question's
evidence sessions, whole, oldest first: the ceiling of the answering step (a
perfect retrieval). `full_history` hands it every session. Both are built from
the benchmark file, so a run of them alone ingests nothing and needs no
database; `--dry-run` prices them at their real size (about 124k tokens per
LongMemEval-S question for `full_history`, so run it only after reading the
estimate).

**Re-scoring a saved run.** `--rescore <report.json>[,…]` with
`--benchmark-path` and `--bench-dir` (the run's cache) recomputes answer-turn
evidence and the loss split for an earlier report from the contexts it was
answered from: no model call, no database. A record is linked only when the
answer cached for its context is its own answer; the output
(`<report>.rescored.json` / `.md`) counts the linked records and shows how many
wrong answers moved from each session-level bucket to each new one.

**Fair comparison.** Every LongMemEval report ends with a table of published
results (`PUBLISHED_LONGMEMEVAL` in `eval_bench_data.py`): source, answer
model, judge, context tokens, whether anything was retrieved, score and known
caveats, with this run's cells under the same columns. The published rows are
collected from their sources, not reproduced, and the table says so.

**Comparability.** Published numbers on these benchmarks come from specific
answer and judge models, and the answer model moves a score more than the
memory does. LongMemEval's official judge is `gpt-4o-2024-08-06` at
temperature 0 with at most 10 tokens; any other judge (a local model, say) is a
deviation and the report names it. State beside every number of ours: the
answer model, the judge, the context budget, the ingest mode, the subset (and
its per-type counts), and the dataset file's SHA-256. Compare it only with
published rows that used the same answer model and the official judge, and
read it beside the same answer model's `evidence_only` score (the reader's own
ceiling) and, when it was run, `full_history`.
LongMemEval-S histories (~115k tokens) do not fit a local 32B model's
context.
On LoCoMo the conversations fit any modern context, so a LoCoMo score means
little without a full-context row from the same answer model. Many LoCoMo
comparisons use an LLM judge rather than the official F1; ours is F1.

**Where a run departs from the published protocol**, and says so in its report:

- The reader prompt is LongMemEval's own (`prepare_prompt`, without chain of
  thought), but its history is what the system retrieved, as the eval renderer
  (`eval_answer.render_bundle`) writes it: one session block per session, with
  its date, holding every fragment recall returned from it in conversation
  order (fragments of one session are never numbered as separate sessions);
  an extracted fact as one line without a date (the `search_memory` tool shows
  a fact without its date too). The parity cell's history is the tool message
  itself. A cached answer is reused only for the exact prompt.
- Turns are dated by their session; turn `n` of a session is stamped
  `n × 30` seconds after its start (the benchmarks date sessions only).
- Extraction runs over consecutive windows of 20 turns, once per role, as
  many as the session needs. This is the benchmark's own transcript shape,
  not the product's conversation ingest: a change to how the product reads
  a conversation does not move these results until the benchmark is ported
  to it. The dedup ledger (`ingested_items`) is not written.
- LoCoMo's two speakers are written as the user side (the first speaker) and
  the assistant side (the second), each line prefixed with the speaker's name;
  in extract mode the second speaker's facts are therefore agent-generated.
  The category 5 choice order is seeded per question instead of drawn at
  random, and the adversarial answer comes from `adversarial_answer`.
- A hosted reasoning model runs at its provider's default reasoning effort,
  with no sampling temperature.

**Next benchmark.** BEAM (ICLR 2026, conversations of 128K to 10M tokens,
nugget-scored by an LLM judge) measures memory beyond any context window, which
LongMemEval-S does not; it is the next one to support.

## Ingestion Pipeline

The full pipeline: extract facts with their mentions and relations, resolve
conflicts, write the graph with evidence, track dedup state.

```python
from robothor.memory.ingestion import ingest_content

result = await ingest_content(
    content="The board approved the Q3 budget. CFO Jane Smith presented the numbers.",
    source_channel="email",
    content_type="decision",
    metadata={"email_id": "msg-123", "from": "cfo@example.com"},
)
```

Valid channels: `discord`, `email`, `cli`, `api`, `telegram`, `gchat`, `voice`, `mcp`, `camera`, `conversation`, `crm`.

`role=` (`user`, `assistant`, `tool`) names the speaker and so the facts' origin;
`read_only_context=` is background the model sees but never extracts from;
`scope=` asks for a private write (see [Write path](#write-path)). Conversation
transcripts do not come through here: conversation ingest has its own extraction
(see [Conversation facts](#conversation-facts)). The result
reports `facts_processed`, `fact_ids`, `mentions_written`, `relations_stored`,
`relations_unresolved` and, when extraction failed, `extraction_failed` and
`extraction_error`.

## Dedup and Watermarks

Conversation ingest keeps one watermark row per conversation in
`ingested_items` (`source_name = 'conversation_facts'`, `item_id` the session
key; `content_hash` holds the last `chat_messages.id` extracted and the run's
claim), and one row per window it skipped (`conversation_facts_skipped`; listed and retried by `python -m
robothor.memory.conversation_skips`); see
[Conversation facts](#conversation-facts).

Content hashing prevents re-processing the same data:

```python
from robothor.memory.ingest_state import content_hash, is_already_ingested, record_ingested

h = content_hash({"subject": "Q3 Budget", "body": "..."}, keys=["subject", "body"])
if not is_already_ingested("email", "msg-123", h):
    # Process and ingest
    record_ingested("email", "msg-123", h, fact_ids=[1, 2, 3])
```

## Memory Blocks

Named text blocks for structured agent working memory. Predefined blocks: `persona`, `user_profile`, `working_context`, `operational_findings`, `contacts_summary`. Each has a `max_chars` limit and usage tracking. Accessed via MCP tools (`memory_block_read`, `memory_block_write`) or direct SQL.

**Learned preferences.** An agent that names `preferences` in
`warmup_memory_blocks` can read this block at startup. Its generated
entries cite shared facts. Personal chat facts stay outside this scan.
Warmup can also show reminders to check older preferences. Similarity
to a newer fact is a reason to ask. It does not prove a contradiction.

A correction or forget removes the affected citations in the same
transaction. A preference remains if it has other current support.
Withdrawing the last source of a reminder clears that warning.
Changing only the indexing tags preserves the original statement.
Automatic consolidation also keeps the original citation when its
recorded links lead to a current shared summary. The summary cannot
independently reinforce that preference. If it repeats only the cited
sources, it cannot flag the preference as stale either. A summary with
an additional source can still prompt a check. An ordinary replacement
or an expired link does not carry support forward.

A later extraction can propose a corrected preference only while the
source qualifies. The scan uses the original creation date, so editing
an older fact does not reopen its scan window. Staff can write an
explicit note if guidance needs to take effect immediately.

The scan considers up to 80 recent candidates. It checks for current
sources and gives uncited facts priority. A fact already credited as
support is skipped before generation and cannot confirm itself again.
A generated label such as “Prefers” with no object cannot serve as a
preference. Its source remains eligible for another attempt. Repeated
attempts can still use inference capacity.

A fresh block read checks cited facts against their current validity
windows, including preferences written in the older summary and JSON
format. This takes one additional query for a block with citations.
If a saved warning points at its own supporting summary, Genus also
checks the inputs behind that summary. If an evidence query fails
during a batch read, Genus omits
preferences and keeps the other blocks. A single read returns an error
without the unchecked preference text. A prompt already sent to a model
does not change.

Read-time filtering leaves the stored document untouched. The block
tool marks a changed view with `filtered: true`. Treat this as read-only.
Replacing the block with that view would discard hidden entries.
A portable export that includes memory uses the full stored document,
including entries outside their current validity windows.

Genus leaves unlinked entries and handwritten notes alone. It recognizes
the original generated summary by matching it to the stored entries.
Review older mismatched prose, uncited entries and references to facts
edited before upgrade manually. A citation identifies a source but
cannot verify the model's interpretation of it.

**Working context.** A correction or forget affecting shared evidence rebuilds an existing
generated `working_context` in the same transaction. A fresh engine read sees
the new snapshot. This can delay the edit while another refresh finishes.
The renderer reads current tasks, facts and intents without calling a model.
A background refresh and a note appended before compression use the same
block lock. A staff member can still write a manual block.

Genus puts the snapshot above freeform text on the next refresh. A marker
separates the generated section from notes. A note saved before the first
scheduled run leaves future refreshes enabled. The append tool and the
compression hook keep up to 20 recent entries together. They skip duplicate
lines and preserve the snapshot and any separately written list. The tool
can request a smaller limit. A full block write still replaces the content.
A write to a previously pruned working context reports an error.

On upgrade, Genus replaces recognizable old tasks, facts and intents.
It keeps ordinary notes after the last fact. Some older intent lists have
no clear boundary between an intent and a note. Genus saves uncertain lines
for review and continues refreshing the live block. With an enforced character
limit, Genus keeps a complete snapshot if it fits. Otherwise it keeps any
notes that fit together and tries again on the next refresh. It saves
displaced notes in the same review log without truncating them.

**Recover a note.** An authorized operator can find the affected block in
the tenant's existing `memory_block_prune_log`. Match the tenant, block ID,
`working_context` name and the reason `ambiguous_context_notes` or
`context_notes_over_budget`. Inspect the matching row's `content_snapshot`
in place. Check each line against current facts and standing instructions.
Use `append_to_block` on that tenant's `working_context` to add only a
verified note. Read the block again to check the new note and the current
snapshot. Restoring an entire old block could bring back a withdrawn fact.
The application logs only the reason and character count.
