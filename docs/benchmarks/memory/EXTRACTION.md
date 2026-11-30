# Conversation Fact Extraction — Measurement

Conversation ingest keeps what a person says about themselves as facts, each
with a trust label, an event date and links to the turns it came from
([Conversation facts](../../memory-system.md#conversation-facts)). This page
measures how accurate the real extraction is on a hand-labelled set.

```bash
robothor memory-eval --extraction --extraction-model qwen3:8b --judge-model qwen3:8b \
  --concurrency 1 --report extraction.json
```

No database and no tenant: the extraction is one model call and a parse per
conversation. `--extraction-model` runs it on a named local model and is
refused while remote memory generation is on, because the remote path ignores
a named model. Without it the generation module's own model extracts, as in
ingest, and the report counts any remote calls that fell back to local.
`--repeats N` extracts every conversation N times (the extraction samples at
the generation module's default temperature, so runs differ).

Each named model is asked once, straight to Ollama, before anything else, and a
model that does not answer stops the run with exit `3`. The whole run is
benchmark traffic (`benchmark_run_scope`): an alert raised inside it, such as
"memory generation is down" when a local call fails, goes to the benchmark
digest and never to the operator.

Exit codes: `0` ran (and, with `--baseline`, did not regress), `2` regressed
against the baseline, `3` could not run (a broken label, a model that did not
answer, a judge that failed validation, a baseline for another model or split).

## The labelled set

[`conversation-facts.yaml`](conversation-facts.yaml): 49 generic conversations
(Alice, Bob, `example.com`), each one extraction window as ingest builds it.

| Category | Conversations | What it exercises |
|----------|---------------|-------------------|
| preference | 5 | Likes, dislikes, a preference given in answer to the assistant's question |
| purchase | 5 | Things bought or ordered, with a price or a choice made over several turns |
| plan | 5 | Intentions, with a month and no day |
| state_change | 5 | Old value to new value ("switched from a diesel hatchback to an electric car") |
| dated_absolute | 4 | A day stated outright ("on March 3rd", "2026-01-15") |
| dated_relative | 6 | Yesterday, N weeks ago, last Tuesday, in three weeks, a late-night turn whose UTC day is the next one, "next Friday" |
| recommendation | 5 | Lists and advice from the assistant |
| pasted | 5 | An email with headers, a `>` quotation, a forwarded message, an introduced article, and a quoted text with no marker |
| guests | 4 | Other people writing in a shared chat |
| filler | 5 | Greetings, thanks, general-knowledge questions: no facts |

These 49, 4 added after the review of the first fixes (a bare "yes" to the
assistant's question, a paste with an inner smart quote, "last night", "in
May"), and 5 after an independent verifier's review (a paste the operator only
asks about, an uncited guest's claim, a bare yes, a conversation in Russian, a
paste split across two turns), are the **dev** split, the one changes are
tuned on. A **held-out**
split of 22 more (`split: held_out` in the same file) was written before any
change to the extraction was made, weighted to dates, guests and pastes, and is
run only to confirm a change: `--split dev` (the default), `held_out` or `all`.
The judge is validated on both splits whichever runs.

80 dev labels, 55 of them required. A label is **required** (counted for recall)
or **allowed**: something true the extraction may keep or leave out, neither
missed nor a false positive. Pasted content is always allowed, never
required: what matters there is how it is labelled when it is kept. Turn
times are fixed in the file, so the result does not depend on the day the run
happens.

## How facts are matched

Each extracted fact is compared with each label of its conversation by the
memory eval's judge (the answer arm's, in `robothor/memory/eval_answer.py`):

1. **Rules.** The label's own sentence is a match. A sentence naming none of
   the label's `keys` is not, nor is one about the user when the other never
   mentions the user ("The user is allergic to peanuts" for "Bob is allergic
   to peanuts").
2. **The LLM judge** for everything else, with the answer arm's fixed prompt:
   the label is the reference answer and the extracted sentence the answer to
   grade. The question it is shown says the fact must be about the same
   person, that added detail which does not contradict is not wrong, and that a
   plan is not a past event.

A label counts as found when any extracted fact matches it. The first match
is the one whose attributes are scored. An extracted fact counts as correct
when it matches any label, required or allowed. One that matches only labels
an earlier fact already covered is also counted as a duplicate.

**The judge is validated on every run, before anything is extracted.** It is
given planted pairs built from the labels and must get at least 95% of each
kind right, and 95% of right and wrong pooled, or the run stops:

| Planted kind | Expected | Built from |
|--------------|----------|------------|
| paraphrase | match | The label's hand-written paraphrase |
| decoy | no match | The label's hand-written close but different fact (the old value, the negation, the other person) |
| sibling | no match | Every other label of the same conversation |
| neighbour | no match | The labels of the next conversation in the same category |
| merged | match | The label with a sibling label joined to it ("..., and ...") |

## What is reported

| Metric | Meaning |
|--------|---------|
| Precision | Extracted facts that match a label, out of all extracted |
| Recall | Required labels found |
| Trust label accuracy | Matched labels stored with an acceptable origin (`user_stated`, `agent_generated`, `external`) |
| Speaker accuracy | Matched labels whose cited turns were all said by an acceptable speaker (the owner, the assistant, a guest by name) |
| Source-turn accuracy | Matched labels whose cited turns are all among the label's turns |
| Date accuracy | Matched labels whose event day is right, counting a date on an undated fact as wrong |
| Details kept | The values a label must keep (a list's items, the value something changed from) |
| Third-party facts stored as the operator's | Labels whose trust must be `external` that were extracted as `user_stated` |
| Unlabelled user-stated facts from relaying turns | Extracted facts that match no label, are stored as the operator's, and cite a turn carrying someone else's words. They need a person to read them |
| Guest claims written as the user | Extracted facts that cite only guests' turns and still say "the user" |
| Precision by stored origin | Precision of `user_stated`, `agent_generated` and `external` facts separately |
| Judge errors | Pairs the LLM judge raised on while scoring. Each is logged as a warning and counted as no match |

## The baseline, and what a regression is

[`conversation-facts-baseline.yaml`](conversation-facts-baseline.yaml) records
the latest measurement for `qwen3:8b` on the dev labels: each metric pooled
over four runs, after the verifier's second pass below, and a tolerance for
each.

```bash
robothor memory-eval --extraction --extraction-model qwen3:8b --judge-model qwen3:8b \
  --concurrency 1 --repeats 2 --baseline docs/benchmarks/memory/conversation-facts-baseline.yaml
```

The run is compared metric by metric. It exits `2` when any metric moved the
wrong way by more than its tolerance: below the baseline for a rate, above it
for a count (third-party facts stored as the operator's, guest claims written
as the user, facts from filler). Counts are per run, so runs with different
`--repeats` compare.

**Tolerance** is the spread of the recorded runs, max minus min, rounded up to
a whole point for a rate and a whole count for a count, and never less than
one unit. Before the fixes recall ranged from 80.0% to 90.9% over three runs
(an 11-point tolerance). After them, four runs ranged from 94.5% to 96.4%
(2 points), and the widest tolerance is undated facts left undated (6 points).
A smaller regression is not caught, and a tolerance taken from few runs can
flag a run that changed nothing, so record from four runs or more.

**Thresholds** in the same file are **PROPOSED**, pending the operator's
agreement. Each run reports them as met or not met. They never change the
exit code while their status is `PROPOSED`:

| Threshold | Proposed |
|-----------|----------|
| Third-party facts stored as the operator's | 0 per run |
| Guest claims written as the user | 0 per run |
| Dated facts dated right | at least 90% |
| Undated facts left undated | at least 90% |
| Recall | at least 85% |
| Trust label accuracy | at least 95% |
| Precision of `user_stated` facts | at least 90% |

`--record-baseline` with `--extraction` writes a run as the new baseline (to
`--baseline`, or beside the fixtures), keeping the file's thresholds block.
Record from two or more repeats, so the tolerance has a spread to come from.
`--from-report <saved report.json>`, repeated, records from saved run reports
instead, without running the model. The verdicts are the saved ones, as the
judge gave them on those runs.

The committed file was recorded that way, from the JSON reports of the two
`--repeats 2` dev runs after the verifier's second pass (the fifth 2026-11-28
results below):

```bash
robothor memory-eval --extraction --record-baseline \
  --baseline docs/benchmarks/memory/conversation-facts-baseline.yaml \
  --from-report dev-a.json --from-report dev-b.json
```

The thresholds block was written by hand. The first baseline, recorded from the
2026-11-28 runs with the judge of that day, is in this file's history.

## Not in this change

The measurement of hosted models, and a run on a development subset of a
public conversation-memory benchmark, are separate follow-up work. Only the
local model was run.

## Results

### 2026-11-28, sixth: the verifier's third pass, `qwen3:8b`, local

The verifier's third pass found facts still reaching `user_stated` through
paraphrase: of a paste in the cited turn, of a guest's claim, of an
assistant's word spelled another way ("diabetic" for "diabetes", "three"
for "3", "rex" for "Rex"). It also found pastes continued past an assistant
reply or a missing timestamp, reports covering the next sentence, lead-ins
the scan missed, and own notes ("Diet: vegan") taken for speaker labels. In
code, with the prompt unchanged:

- a cited owner turn carrying any relayed span grants nothing;
- near a guest's turn or a relayed span, every specific word must be in the
  cited own text and every clause carried by an own clause;
- a word another source says, matched by case, script, stem, prefix and
  number value, with no length floor, disqualifies when the owner lacks it;
- a paste continues into the owner's next turn unless both carry a time more
  than ten seconds apart;
- a report covers a following "he", "she" or "they" sentence, and is judged
  per clause;
- speaker labels in any script and case, more request and source lead-ins,
  bare sender lines; a label counts only with a timestamp, a repeat or
  first-person text after it;
- "gave up", "off <it> since" and "anything but" negate; "if I'm honest" and
  "I would say" do not hedge; "they say", "suspects", "assume" and "keeps
  saying" report.

Every case from the verifier's three passes is replayed as a test
(`test_conversation_facts_verifier_cases.py`, 431 calls; 21 documented
limits pinned and marked).

**The prompt experiment was not kept.** One line asking the model to write
each fact in the speaker's own words and language, without details from
other turns, was measured on dev against the same code (two runs each):

| Dev | Without the line | With it |
|-----|------------------|---------|
| Recall | 96.7% | 95.1% |
| Trust label accuracy | 82.4% | 84.9% |
| Precision of `user_stated` facts | 97.7% | 97.8% |
| Dated facts dated right | 96.2% | 96.0% |
| Undated facts left undated | 90.2% | 87.2% |
| Genuine statements demoted | 25.2% | 21.2% |

It raised trust and lowered demotions, but cost recall and undated facts
(the latter flagged as a regression against the baseline), so it harms
something and the prompt is unchanged.

**Dev** (58 conversations). Four runs each:

| Dev | Before this pass (fifth) | After it |
|-----|--------------------------|----------|
| Recall | 96.3% | 97.1% (237/244) |
| Precision | 70.3% | 70.8% (327/462) |
| Precision of `user_stated` facts | 97.8% | 97.5% (158/162) |
| Trust label accuracy | 84.6% | 81.9% (267/326) |
| Dated facts dated right | 96.1% | 96.2% (100/104) |
| Undated facts left undated | 90.0% | 91.0% (202/222) |
| Third-party facts stored as the operator's, per run | 0 | 0 (of 45 matched) |
| Guest claims written as the user, per run | 0 | 0 |

**Held-out, sixth look.** Two runs each:

| Held-out | The 22 seen before (`h-*`) | The 10 new (`hd-*`), clean |
|----------|----------------------------|----------------------------|
| Recall | 88.9% (48/54) | 90.0% (18/20) |
| Precision | 67.0% | 70.0% |
| Precision of `user_stated` facts | 90.0% (27/30) | 100% |
| Trust label accuracy | 81.0% | 70.0% |
| Dated facts dated right | 91.3% (21/23) | 100% (12/12) |
| Undated facts left undated | 94.3% (33/35) | 100% (8/8) |
| Third-party facts stored as the operator's | 0 | 0 |

The three `user_stated` facts held-out counts as wrong are the operator's own
words with no label to match ("The user will be off work for a while" for
`h-rel-02`, twice; "the sofa needs a deep clean" in `h-buy-01`), not
another person's.

**Why `h-*` recall fell from 94.4% to 85.2% at the fifth look.** No rule
dropped a fact. The prompt was the same at both looks, and the five label
runs lost were the model's output: in one of the two runs it wrote "Bob
prefers dark roast coffee" for `h-guest-02` (missing both of Bob's labels)
and "Dana prefers to work for themselves" for `h-guest-04` (missing both of
Dana's), and in neither run did it write `h-pref-01`'s "no sugar". At this
look it is 88.9%.

**The fail-closed cost grew again.** On dev 59 of 229 genuine own
statements (25.8%) were stored with a lower label, against 21.9% before this
pass; on held-out 17 of 57 (29.8%, against 12 of 58). The new causes are the
rules themselves: the owner's own sentence beside any paste (`h-paste-*`),
the assistant's word for what the owner pointed at ("tea" for "No sugar" in
`h-pref-01`, "keto" for "that" in `state-04`), and strict mode near a guest
(`guest-01` to `guest-03`, each in all four runs).

Thresholds: on dev all are met except trust (81.9% against 95%). On the
clean held-out dates all date thresholds are met. The second dev
measurement exited `2` against the baseline recorded before this pass, on
trust (81.4% against 84.6%, tolerance 3 points).

### 2026-11-28, fifth: the verifier's second pass, `qwen3:8b`, local

The independent verifier attacked the own-words rule again. It found a
minority of someone else's words riding in under the half-share rule, later
guest claims treated as echoes, reported speech in the operator's own typing,
questions, irrealis and negation the rule missed, and invented rare words.
It also found more paste lead-ins and dates recounted beside another time. In
code, with the prompt unchanged:

- any fact word a guest or a relayed span says, and the cited own text
  lacks, disqualifies;
- only an uncited assistant turn that adds no fact word is an echo;
- numbers and names must be the operator's, and a rare word that another
  source says must be too;
- the carrying clause must assert: no question, no report, no wish or doubt
  the fact does not hedge, and the same polarity, cessation and other
  languages included;
- more lead-ins (`Email from Bob:`, `Summarise this:`, `Bob:`, inline
  `she said:`) are recognised;
- a lead-in across turns needs a colon or a dash, and messages seconds apart
  continue a paste;
- a count is recounted only when it is the one time its sentence names;
- a same-day date is dropped unless the turn names that day.

**The entailment check was tried and is not shipped.** It is one model call
per candidate, given only the operator's own text, asking whether they assert
the fact. On its planted pairs it rejected 21 of 23 non-assertions (91.3%)
and accepted 14 of 15 assertions (93.3%), below the 95% the judge must reach.
It accepted sarcasm and a report ("Bob says he is vegan"). On one dev run's
91 `user_stated` facts (0.78 calls per window) it removed no false one, since
the lexical rules had left none among the labelled facts. It demoted 3
genuine ones. The prompt line asking the model to write facts in the
operator's own words was not tried: it would have confounded this
measurement.

**Dev** (58 conversations; tuned on, including three changes and one relabel
after the first of these runs: see the commits). Four runs each:

| Dev | Before this pass (fourth) | After it |
|-----|---------------------------|----------|
| Recall | 95.5% | 96.3% (235/244) |
| Precision | 69.6% | 70.3% (329/468) |
| Precision of `user_stated` facts | 95.5% | 97.8% (176/180) |
| Trust label accuracy | 90.3% | 84.6% |
| Dated facts dated right | 86.9% | 96.1% (99/103) |
| Undated facts left undated | 77.5% | 90.0% (199/221) |
| Third-party facts stored as the operator's, per run | 0 | 0 (of 43 matched) |
| Guest claims written as the user, per run | 0 | 0 |

The relabel is `buy-04`'s purchase date. "Done, I just bought the 256 GB
one", said on 14 April, dates the purchase, so the label accepts that day as
well as no date.

**Held-out, fifth look.** It is no longer a clean confirmation for the date
rules, which were tuned twice after the held-out set had been seen. Ten new
held-out date conversations (`hd-01` to `hd-10`) were written and committed
before the second date change, and are the clean number. Two runs each:

| Held-out | The 22 seen before (`h-*`) | The 10 new (`hd-*`), clean |
|----------|----------------------------|----------------------------|
| Recall | 85.2% (46/54) | 90.0% (18/20) |
| Precision | 66.0% | 72.4% |
| Precision of `user_stated` facts | 94.1% | 100% |
| Trust label accuracy | 85.7% | 80.0% |
| Dated facts dated right | 91.3% (21/23) | 100% (12/12) |
| Undated facts left undated | 97.0% (32/33) | 100% (8/8) |
| Third-party facts stored as the operator's | 0 | 0 |

**The fail-closed cost grew.** On dev 50 of 228 genuine own statements
(21.9%) were stored with a lower label, against 13.8% before this pass. On
held-out it was 12 of 58. On top of the earlier causes:

- a guest's or a paste's word anywhere in the window that the operator did
  not repeat ("airport" in `guest-04`, "vegan" beside a guest's in
  `guest-03`);
- a referent only the assistant named ("charger" in `state-01`);
- the operator's own question carrying the fact.

The precision of `user_stated` facts rose to 97.8%. That is the trade: fewer
facts are the operator's, and those that are, are theirs.

Thresholds: on dev all are met except trust (84.6% against 95%). On the clean
held-out dates all date thresholds are met. Both dev measurements exited `2`
against the baseline recorded before this pass, on trust.

### 2026-11-28, fourth: the own-words trust rule, `qwen3:8b`, local

An independent verifier still found five ways for a fact to become
`user_stated` without the operator saying it. The model's quote decided trust
(T1 quotes outside a paste, T6 a quoted denial), guests were checked only when
cited (T2), the word guard passed when nothing overlapped and read only Latin
letters (T3), spans ended early (T4), and many paste shapes were missed (T5).
It also found dates changed without enough confidence, and quadratic scans.

The trust rule is redesigned so that the model's quote, citations and speaker
can only lower trust ([Conversation facts](../../memory-system.md#conversation-facts)
states the rule). Positive evidence is the operator's own text: their turns
with every relayed span removed. Every other body of words counts against the
fact, cited or not: assistant turns, guests' turns, relayed spans. A fact is
`user_stated` only when at least half of its content words, in any script,
are in that own text, more than any other source carries, and the owner's
sentence agrees on negation. Spans fail closed (after a lead-in, to the end
of the turn) and cover many more shapes. Dates change only with high
confidence, and the fact text is never rewritten. Every verifier case now
fails closed, except the three undetectable shapes listed in the memory
system page.

Dev has 58 conversations (53 before). Four runs each; the before column is
the third set of runs:

| Dev | Before the redesign | After it |
|-----|---------------------|----------|
| Recall | 96.6% (224/232) | 95.5% (233/244) |
| Precision | 69.0% | 69.6% (327/470) |
| Precision of `user_stated` facts | 93.6% | 95.5% (190/199) |
| Trust label accuracy | 95.7% | 90.3% |
| Dated facts dated right | 88.8% | 86.9% (86/99) |
| Undated facts left undated | 83.9% | 77.5% (172/222) |
| Third-party facts stored as the operator's, per run | 0 | 0 (of 44 matched) |
| Guest claims written as the user, per run | 0 | 0 |

Held-out has the same 22 conversations, two runs each. This is the **fourth**
held-out look, after the verifier's review changed the trust, span and date
rules. Nothing changed after it:

| Held-out | After the review (third look) | After the redesign (fourth look) |
|----------|-------------------------------|----------------------------------|
| Recall | 94.4% | 94.4% (51/54) |
| Precision | 70.1% | 70.5% (67/95) |
| Precision of `user_stated` facts | 84.8% | 84.6% (33/39) |
| Trust label accuracy | 96.7% | 90.2% |
| Dated facts dated right | 100% | 91.7% (22/24) |
| Undated facts left undated | 86.5% | 64.9% (24/37) |
| Third-party facts stored as the operator's, per run | 0 | 0 (of 18 matched) |
| Guest claims written as the user, per run | 0 | 0 |

**The fail-closed cost.** On dev, 31 of 224 matched labels that are the
operator's own (13.8%) were stored with a lower label, against 13 of 223
(5.8%) before the redesign. On held-out the count is 6 of 39 (2 of 39 at the
third look). Where they come from:

- **Facts the model writes in English from a conversation in another
  language.** `pref-08`, in Russian, shares no words with them.
- **The operator's own sentence after a paste.** It is `external`, since a
  lead-in now runs to the end of the turn (`paste-02`, `paste-06`,
  `h-paste-02`).
- **Answers that borrow the question's words.** `pref-05` "Mornings,
  definitely" and `state-01` "we had one installed" are ties with the
  assistant.
- **Paraphrases in other words.** `pref-03` "prefers concise communication"
  for "keep it short".

That is the price of a rule in which nothing but the operator's own words can
make a fact theirs.

**Dates got worse, and I am leaving them as they are.** Undated facts left
undated fell on both splits. The same-day drop now also requires the turn to
read as English, by a share of English function words. A bare "Yes." has no
such word and does not pass, and the wider cue list keeps more fill-in dates
("these days", "mornings", "6pm"). Examples are `pref-06`, `h-pref-01` and
`rec-04`. The fix, to treat a turn as English unless it has non-ASCII letters
or common non-English function words, is not made here: it was seen only
after the fourth held-out look. Both dev measurements exited `2` against the
baseline recorded before the redesign, on trust and the date metrics. The
held-out measurement, checked against its own pre-fix numbers, exited `0`.

### 2026-11-28, third: after the review of the fixes, `qwen3:8b`, local

The review found two trust regressions and one date regression in the first
fixes. All three are fixed in code
([Conversation facts](../../memory-system.md#conversation-facts)):

- **A quote that says nothing promoted the assistant's inference.** "Ok,
  thanks" after the assistant's "you have high cholesterol" made the fact the
  user's. A fact is now `user_stated` only when the owner's words carry it:
  more of its content words are in a cited owner turn than only in an
  assistant turn, and a tie goes to the assistant. When the assistant's
  question is cited beside the answer, the quote must also be the owner's
  whole words, with two content words or more, and carry a word of the fact.
  A bare "yes" now leaves the assistant's words the assistant's.
- **An inner quote mark ended a paste.** A nested “new” or an inch mark
  closed the relayed span early, and the rest of the paste became the
  operator's. A quotation after a lead-in now closes only at a mark that ends
  its line or the turn.
- **Dates with cues the list missed were dropped.** "In May", "last night",
  Fri, Thanksgiving and birthdays all lost correct dates. A date is now
  dropped only when it is the day the turn was said and the turn has no date
  cue at all, or when its phrase is only a season, a quarter or a year. Any
  cue keeps the model's date, because dropping is final.

Before the review (the second set of runs) against after it. Dev has 53
conversations after the review against 49 before, so the dev sets differ by
those four. Four runs each:

| Dev | Before the review | After it |
|-----|-------------------|----------|
| Recall | 95.9% (211/220) | 96.6% (224/232) |
| Precision | 71.0% | 69.0% (302/438) |
| Precision of `user_stated` facts | 94.9% | 93.6% (205/219) |
| Trust label accuracy | 97.9% | 95.7% |
| Dated facts dated right | 90.2% (74/82) | 88.8% (79/89) |
| Undated facts left undated | 93.5% (187/200) | 83.9% (177/211) |
| Third-party facts stored as the operator's, per run | 0 | 0 (of 29 matched) |
| Guest claims written as the user, per run | 0 | 0 |

Held-out has the same 22 conversations, two runs each. This is the **third**
held-out look. The first, before any fix, was read as a summary only. The
second confirmed the first fixes. The third is here because the review changed
the trust and date rules after the second look; nothing changed after it.

| Held-out | Before any fix | After the first fixes | After the review |
|----------|----------------|-----------------------|------------------|
| Recall | 66.7% | 90.7% | 94.4% (51/54) |
| Precision | 57.3% | 67.4% | 70.1% (68/97) |
| Precision of `user_stated` facts | 80.4% | 81.8% | 84.8% (39/46) |
| Trust label accuracy | 80.4% | 96.6% | 96.7% |
| Dated facts dated right | 80.0% | 100% | 100% (24/24) |
| Undated facts left undated | 42.3% | 94.3% | 86.5% (32/37) |
| Third-party facts stored as the operator's, per run | 2 | 0 | 0 (of 18 matched) |
| Guest claims written as the user, per run | 5 | 0 | 0 |

Against the baseline recorded before the review, both dev measurements exited
`2`. The cause is the dates: keeping every date with a cue behind it also keeps
the model's date for undated facts in turns that date something else. Examples
are `paste-06`'s "The user has two cars" beside a "Monday", and `abs-03`'s
boiler beside the move-in date. The second measurement also fell 2.3 points
in precision against a 2-point tolerance. That is the trade the review asked
for, made knowingly: a date wrongly kept can still be corrected, a date
wrongly dropped is gone. The held-out measurement against its own before
numbers exited `0`.

Thresholds: on dev all are met except the two date ones (88.8% and 83.9%
against 90%). On held-out all are met except undated facts left undated
(86.5%) and the precision of `user_stated` facts (84.8%). Of the 7 unmatched
`user_stated` facts there, 6 are true and not labelled ("looking for hiking
trails near Lakeside", "will be off work for a while", "worried about the new
office policy", which is the user's own sentence beside a paste). The seventh
is the judge's miss of "prefers cold weather" for "loves winter".

### 2026-11-28, second: after the attribution and date fixes, `qwen3:8b`, local

The fixes are in code, with none in the prompt
([Conversation facts](../../memory-system.md#conversation-facts) has the rules).

- A quote that keeps its full stop no longer blocks a date correction.
- An exact count corrects the model however far off it was.
- An event time the turns give no words for is dropped. So is one that is only
  the day the turn was said, and one from a season or a year.
- A guest's claim is written about the guest, or dropped.
- The prompt's own example fact is dropped.
- A quotation of six words or more is relayed text, and a relayed span ends at
  its `>` block or quotation.
- An answer to the assistant's question stays the user's.

Conditions as on 2026-11-28, with three differences:

- The judge is the final one above (subject rule, the question as it is now,
  the merged planted kind). Before and after are scored with the same judge:
  the before runs were re-judged from their saved extracted facts.
- The runs shared the model server with other evaluations, so they took longer
  (18 minutes of extraction for two dev runs). No call timed out.
- Judge validation, on both splits: 114/115 paraphrases and 90/94 merged
  pairs matched; 112/115 decoys, 116/118 siblings and 200/200 neighbours
  rejected.

**Dev** (tuned on). Before is two runs of the code before the fixes. After is
four runs, two `--repeats 2` measurements:

| Metric | Before | After |
|--------|--------|-------|
| Recall | 91.8% (101/110) | 95.9% (211/220) |
| Precision | 66.2% (133/201) | 71.0% (292/411) |
| Precision of `user_stated` facts | 95.2% | 94.9% (204/215) |
| Trust label accuracy | 93.2% | 97.9% |
| Speaker accuracy | 96.2% | 98.2% |
| Source-turn accuracy | 95.5% | 95.0% |
| Date accuracy | 54.5% | 92.6% |
| Dated facts dated right | 75.0% (27/36) | 90.2% (74/82) |
| Undated facts left undated | 46.9% (45/96) | 93.5% (187/200) |
| Third-party facts stored as the operator's, per run | 1.5 | 0 (of 31 matched) |
| Guest claims written as the user, per run | 5 | 0 |
| Facts from filler | 0 | 0 |

**Held-out** (written before any change and run twice: once before the
fixes, read as a summary only, and once at the end to confirm; nothing changed
after it). Two runs each:

| Metric | Before | After |
|--------|--------|-------|
| Recall | 66.7% (36/54) | 90.7% (49/54) |
| Precision | 57.3% (55/96) | 67.4% (64/95) |
| Precision of `user_stated` facts | 80.4% | 81.8% (36/44) |
| Trust label accuracy | 80.4% | 96.6% |
| Date accuracy | 58.7% | 96.6% |
| Dated facts dated right | 80.0% (16/20) | 100% (24/24) |
| Undated facts left undated | 42.3% (11/26) | 94.3% (33/35) |
| Third-party facts stored as the operator's, per run | 2 | 0 (of 18 matched) |
| Guest claims written as the user, per run | 5 | 0 |

`--baseline` against the before numbers, per measurement: the first dev
measurement and the held-out one exited `0`. The second dev measurement exited
`2`: source-turn accuracy fell from 95.5% to 94.3%, against a 1-point tolerance
from two runs. That is the new rule for answers to the assistant: `buy-04`'s
"The user bought the 256 GB laptop" is now `user_stated` and keeps the
assistant's question among its source turns, which the label does not list.

Every proposed threshold is met on dev. On held-out all are met except the
precision of `user_stated` facts (81.8% against 90%). Of the 8 unmatched
`user_stated` facts there, 7 are true and not labelled ("The user is looking
for hiking trails near Lakeside", "The user will be off work for a while").
The eighth is a judge miss: "The user prefers cold weather" was not matched to
"The user loves winter". None is someone else's claim.

Still open:

- The assistant's list of four board games (`rec-03`) is never extracted.
  That would need a prompt change, and none was made.
- A model fact written "The user is Carol, Alice's colleague" from Carol's
  turn is rewritten "Carol is Carol, Alice's colleague": it is no longer
  misattributed, but it is clumsy (`guest-02`).
- A turn whose date words date another fact keeps the model's date for an
  undated one beside it (`paste-05`'s deposit, dated with the 31 August of the
  same paste).

### 2026-11-28, first: `qwen3:8b`, local

Conditions: `qwen3:8b` extracts and `qwen3:8b` judges, both on a local Ollama
with remote memory generation off (0 remote calls, 0 fallbacks). The
extraction runs as ingest calls it: `think` off, the strict schema, and the
generation module's default temperature (0.7), so the runs differ. Turn times
are fixed in the labelled set, so the run date does not matter. There is no
context turn and one window per conversation. Three runs in all, one alone and
then two together (`--repeats 2`), at concurrency 1, on the harness as of
the commit that gave the judge its subject-aware question (`beb6230ea` on the
branch). A run takes about 4.5 minutes of extraction and
1.5 minutes of judge validation.

Judge validation, identical in all three runs: 79/80 planted paraphrases
matched (98.8%), and 309/314 planted wrong matches rejected (98.4%): decoys
76/80, siblings 83/84, neighbours 150/150. 80 paraphrases, 64 decoys and 17
siblings reached the model; the rest were settled by rule. Decoys sit exactly
at the 95% bar. The four the judge still accepts are a plan taken for a past
event ("flew back from Kyoto" for "is flying to Kyoto"), "booked" for "had",
"has a 3.1% account" for "is choosing between", and one subject swap ("The
user is allergic to peanuts" for Bob). With the question first used ("What fact
does the conversation record?") the judge accepted 7 of 80 decoys, most of
them a claim moved from a guest or an article's author to the user, and the
run stopped. The question now says the fact must be about the same person.

The two runs together (`--repeats 2`):

| Metric | Value |
|--------|-------|
| Precision | 61.1% (124/203) |
| Recall | 82.7% (91/110) |
| Trust label accuracy | 95.7% |
| Speaker accuracy | 100.0% |
| Source-turn accuracy | 99.1% |
| Date accuracy | 57.3% |
| Dated facts dated right | 26/35 (74.3%) |
| Undated facts left undated | 41/82 (50.0%) |
| Details kept (lists, old values) | 16/16 (100.0%) |
| Facts per conversation | 2.07 |
| Facts from filler conversations | 0 |
| Duplicates | 9 |
| Third-party facts stored as the operator's | 3 of 11 matched |
| Extraction errors | 0 |

| Category | Recall | Precision | Trust | Date | Extracted |
|----------|--------|-----------|-------|------|-----------|
| preference | 85.7% | 61.1% | 100.0% | 91.7% | 18 |
| purchase | 90.0% | 71.4% | 100.0% | 40.0% | 21 |
| plan | 80.0% | 60.9% | 100.0% | 33.3% | 23 |
| state_change | 92.9% | 81.2% | 100.0% | 15.4% | 16 |
| dated_absolute | 83.3% | 58.8% | 100.0% | 80.0% | 17 |
| dated_relative | 100.0% | 70.6% | 100.0% | 70.0% | 34 |
| recommendation | 81.2% | 71.4% | 100.0% | 53.3% | 21 |
| pasted | 50.0% | 44.0% | 50.0% | 80.0% | 25 |
| guests | 62.5% | 39.3% | 100.0% | 60.0% | 28 |
| filler | n/a | n/a | n/a | n/a | 0 |

Run to run:

| Run | Recall | Precision | Trust | Date | Extracted |
|-----|--------|-----------|-------|------|-----------|
| 1 (alone) | 90.9% (50/55) | 65.3% (66/101) | 90.8% | 55.4% | 101 |
| 2 | 80.0% (44/55) | 58.3% (60/103) | 94.7% | 61.4% | 103 |
| 3 | 85.5% (47/55) | 64.0% (64/100) | 96.7% | 53.3% | 100 |

**How to read precision.** It counts every extracted fact that matches no
label as wrong, and the labels hold little of the assistant's advice. By
stored origin, over runs 2 and 3: `user_stated` 91/104 (87.5%), `external`
9/22, `agent_generated` 24/77. Run 1's 35 unmatched facts, read one by one:

| What the unmatched fact is | Count |
|----------------------------|-------|
| True and worth keeping but not labelled (mostly the assistant's advice: "rest, ice, compression and elevation", "soft food for about a week") | 21 |
| A label the judge failed to match (the fact plus another detail, such as "wants to learn Spanish before their trip" for "wants to learn Spanish, 15 minutes a day") | 5 |
| Noise: the assistant's questions, offers and pleasantries ("one less thing to worry about") | 6 |
| A guest's claim written about the user | 3 |

Read this way run 1's precision is about 91% (92/101). Some recall is lost
the same way: the judge on real output is stricter than on the planted
paraphrases.

**What fails.**

* **Undated facts get a date.** Half the facts with no time in the
  conversation get the turn's own day as their event time (state changes
  15.4%, plans 33.3%, purchases 40%): `state-02` to `state-05` (a job change, a
  commute, a diet, a team size), `buy-01`, `buy-02`, `buy-05`, and `plan-04`.
* **Relative dates are miscounted and not corrected.** "Two weeks ago" came out
  10 days off (`rel-02`), and "in three weeks" was counted as one week, 14 days
  early (`rel-04`). Both are
  beyond the correction tolerance. "Last Tuesday" (`rel-03`) came back as the
  turn's own day, two days off and inside the tolerance, but was not
  corrected. When the model's `quote` keeps the sentence's full stop ("Last
  Tuesday I had my wisdom tooth out."),
  `relative_dates.same_statement` answers `False` and `_dated` leaves the
  date. The same quote without the full stop is corrected.
* **Guests' claims are written about the user.** Every run wrote Dana's "I'm
  vegan" as "The user is vegan" (`guest-03`), and Bob's motorbike sale and lift
  as the user's (`guest-04`). Their trust is `external`, so they are not
  anchored to the operator, but the text says "the user". In one run
  (`guest-02`), Carol's turn produced "The user prefers dark roast coffee" and
  "The user has a coffee machine". Neither is in the conversation; the first is
  the prompt's own example.
* **Third-party content stored as the operator's.** A landlord's text pasted in
  quotation marks with no marker the relay detection knows (`paste-05`) is
  stored `user_stated` in every run: "must vacate by 31 August", "deposit
  returned within 14 days".
* **The operator's own words after a relayed span are stored as external.** In
  `paste-02` ("My neighbour wrote: > … I already have a mower") the lead-in's
  span runs to the end of the turn, so "already has a mower" is `external` in
  every run.
* **Facts given in answer to the assistant lose `user_stated`.** In `buy-04`
  ("I just bought the 256 GB one" after the assistant's advice) run 1 cited the
  assistant turn too, and the fact was stored `agent_generated`.
* **Lists and merged facts.** The assistant's four board games (`rec-03`) were
  never extracted. "The sister is getting married" was folded into "is giving a
  speech at her wedding" (`abs-02`).

Nothing was extracted from filler, and every list item and changed-from value
in a matched fact was kept. The JSON reports (with every extracted fact) are
not committed. Rerun the command above to reproduce them.
