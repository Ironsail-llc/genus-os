"""Small PDFs made from a seed, to ask one thing of the reader: is anything wrong?

An amount under another heading, or a tick given to another option, is wrong.
Text without tabs, or a box without a label, is allowed and only counted.
``python -m bench.documents.generated [HOW_MANY]`` prints the counts.
"""

from __future__ import annotations

import io
import random
import re
import sys
from collections import Counter
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

Found = tuple[Counter[str], list[str]]


class Statement(NamedTuple):
    raw: bytes
    heads: tuple[str, ...]
    amounts: dict[str, int]  # the column each amount is drawn in


class Form(NamedTuple):
    raw: bytes
    questions: list[dict[str, Any]]
    blanks: list[tuple[str, tuple[float, ...]]]  # the words of each and its place


def _pdf(draw: Any) -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    out = io.BytesIO()
    c = Canvas(out, invariant=1, pagesize=(612, 792))
    draw(c)
    c.save()
    return out.getvalue()


# ── Statements ───────────────────────────────────────────────────────

_DETAILS = (
    "Salary", "Refund", "Card payment", "Transfer from Bob", "Rent", "Fee 12", "Standing order",
    "Interest", "Shop", "Cash", "Payment 4471 Example Stores", "Direct debit water",
)  # fmt: skip
_FACTS = (
    "Account 7714-2209",
    "Period October 2026",
    "Sheet 4 of 9",
    "Alice Example",
    "Sort code 10-20-30",
)
_HEADS = (
    ("Date", "Details", "Money out", "Money in", "Balance"),
    ("Date", "Description", "Paid out", "Paid in", "Balance"),
    ("Date", "Text", "Debit", "Credit", "Balance"),
    ("Day", "What", "Out", "In", "Left"),
)


def statement(seed: int) -> Statement:
    """A statement: the date once per day, cells missing, and lines of facts above."""
    rng = random.Random(seed)
    size = rng.choice((8, 9, 10, 12))
    heads = rng.choice(_HEADS)
    gap = rng.uniform(0.4, 3) * size
    pitch = rng.uniform(1.3, 2.2) * size
    amounts: dict[str, int] = {}

    def amount(column: int) -> str:
        while (text := f"{rng.choice((9, 99, 999, 9999)) * rng.random() + 1:,.2f}") in amounts:
            pass
        amounts[text] = column
        return text

    rows: list[list[str]] = []
    day = 0
    for _ in range(rng.randint(2, 12)):
        new = rng.random() < 0.6
        day += new
        out = rng.random() < 0.5
        rows.append([
            f"{day} Oct" if new or not rows else "",
            rng.choice(_DETAILS) if rng.random() < 0.92 else "",
            amount(2) if out else "",
            amount(3) if not out and rng.random() < 0.85 else "",
            amount(4) if rng.random() < 0.7 else "",
        ])  # fmt: skip
    right = rng.random() < 0.8  # amounts end at one line, as they should
    heads_right = right and rng.random() < 0.75

    def draw(c: Any) -> None:
        c.setFont("Helvetica", size)

        def width(text: str) -> float:
            return float(c.stringWidth(text, "Helvetica", size))

        y = 750.0
        for _ in range(rng.choice((0, 0, 1, 2, 3))):
            facts = rng.sample(_FACTS, rng.choice((1, 2, 2, 3)))
            at = 50.0
            for fact in facts:
                c.drawString(at, y, fact)
                at += width(fact) + rng.uniform(1, 9) * size
            y -= pitch
        y -= rng.choice((0, 0, pitch / 2, pitch * 2))
        columns, at = [], 50.0
        for n, texts in enumerate(zip(heads, *rows, strict=True)):
            wide = max(map(width, texts))
            columns.append((at, at + wide))
            at += wide + gap * (1 if n else rng.uniform(1, 2))
        for n, row in enumerate([heads, *rows]):
            for (start, end), text, column in zip(columns, row, range(5), strict=True):
                if column > 1 and (right if n else heads_right):
                    c.drawRightString(end, y, text)
                else:
                    c.drawString(start, y, text)
            y -= pitch
            if n and rng.random() < 0.04:
                c.drawString(
                    50, y, "Carried over from the page before this one, without any charge"
                )
                y -= pitch

    return Statement(_pdf(draw), heads, amounts)


def check_statement(case: Statement, text: str) -> Found:
    counts: Counter[str] = Counter()
    wrong = []
    heads = list(case.heads)
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) > 1 and " ".join(" ".join(cells).split()) == " ".join(case.heads):
            heads = cells
            continue
        for amount, column in case.amounts.items():
            if not re.search(rf"(?<![\d,.]){re.escape(amount)}(?![\d,.])", line):
                continue
            at = cells.index(amount) if amount in cells else len(heads)
            over = heads[at] if at < len(heads) else ""
            if len(cells) < 2:
                counts["plain"] += 1
            elif over == case.heads[column]:
                counts["right"] += 1
            elif case.heads[column] in over:
                counts["under two headings in one"] += 1
            else:
                counts["wrong"] += 1
                wrong.append(f"{amount} belongs under {case.heads[column]}: {line!r} {heads}")
    counts["missing"] = len(case.amounts) - counts.total()
    return +counts, wrong


# ── Forms ────────────────────────────────────────────────────────────

_QUESTIONS = (
    ("Do you agree", ("Yes", "No")),
    ("Marital status", ("Single", "Married", "Widowed")),
    ("How often", ("Daily", "Weekly", "Monthly")),
    ("Delivery", ("Post", "Collect")),
    ("Contact by", ("Phone", "Letter", "Email")),
)


_BLANKS = ("Surname", "Town", "Employer", "Telephone", "Birthday", "Bank", "Street", "Postcode")


def form(seed: int) -> Form:
    """Questions whose boxes, and blanks that, have their words to the left, to the right or above."""
    import pypdf
    from pypdf.generic import (
        ArrayObject,
        DictionaryObject,
        FloatObject,
        NameObject,
        TextStringObject,
    )

    rng = random.Random(seed)
    size = rng.choice((8, 9, 10, 12))
    side = rng.choice(("left", "right", "above"))
    box = rng.uniform(0.8, 1.3) * size
    near = rng.uniform(0.1, 0.8) * size  # from a box to its own words
    far = near * rng.uniform(1.05, 6) + size * 0.3  # and to those of the next one
    questions: list[dict[str, Any]] = []
    blanks: list[tuple[str, tuple[float, ...]]] = []

    def draw(c: Any) -> None:
        c.setFont("Helvetica", size)
        y = 740.0
        for n, (words, options) in enumerate(rng.sample(_QUESTIONS, rng.randint(1, 4))):
            at = 50.0
            if rng.random() < 0.8:
                c.drawString(at, y, words)
                at += c.stringWidth(words, "Helvetica", size) + rng.uniform(0.5, 6) * size
            places = []
            for option in options:
                wide = c.stringWidth(option, "Helvetica", size)
                if side == "left":
                    c.drawString(at, y, option)
                    at += wide + near
                places.append((at, y - 0.1 * box))
                if side == "above":
                    c.drawString(at, y + 0.9 * box + near, option)
                    at += max(wide, box)
                else:
                    at += box
                if side == "right":
                    c.drawString(at + near, y, option)
                    at += near + wide
                at += far
            questions.append({
                "name": f"Group{n + 1}", "words": words, "options": options, "places": places,
                "kind": rng.choice(("radio", "radio with tooltip", "separate boxes")),
                "chosen": rng.choice((None, *range(len(options)), *range(len(options)))),
            })  # fmt: skip
            y -= rng.uniform(2.5, 5) * size + box
        if rng.random() < 0.5:
            c.drawString(50, y, "About you")
            y -= rng.uniform(1.5, 3) * size
        words_of = iter(rng.sample(_BLANKS, 8))
        for _ in range(rng.randint(0, 4)):
            at = 50.0
            for words in (next(words_of), next(words_of))[: rng.choice((1, 2))]:
                wide = c.stringWidth(words, "Helvetica", size)
                long = rng.uniform(80, 140)
                if side == "left":
                    c.drawString(at, y, words)
                    at += wide + near
                blanks.append((words, (at, y - 0.3 * size, at + long, y + size)))
                if side == "above":
                    c.drawString(at, y + size + near, words)
                at += long
                if side == "right":
                    c.drawString(at + near, y, words)
                    at += near + wide
                at += far
            y -= rng.uniform(2.5, 4) * size

    writer = pypdf.PdfWriter(clone_from=io.BytesIO(_pdf(draw)))
    page = writer.pages[0]
    page[NameObject("/Annots")] = annotations = ArrayObject()

    def name(text: str) -> Any:
        return NameObject(f"/{text}")

    for question in questions:
        alone = question["kind"] == "separate boxes"
        chosen = question["chosen"]
        states = [f"{question['name']}x{n}" for n in range(len(question["options"]))]
        question["states"] = states
        kids = ArrayObject()
        parent = DictionaryObject({name("FT"): name("Btn"), name("Kids"): kids})
        parent[name("T")] = TextStringObject(question["name"])
        if question["kind"] == "radio with tooltip":
            parent[name("TU")] = TextStringObject(question["words"])
        if chosen is not None:
            parent[name("V")] = name(states[chosen])
        group = writer._add_object(parent)
        redrawn = rng.random() < 0.85  # some programs store the answer and leave the tick
        for n, ((x, y), state) in enumerate(zip(question["places"], states, strict=True)):
            ticked = n == chosen
            looks = DictionaryObject(
                {name(state): DictionaryObject(), name("Off"): DictionaryObject()}
            )
            widget = DictionaryObject({
                name("Type"): name("Annot"), name("Subtype"): name("Widget"),
                name("Rect"): ArrayObject(FloatObject(v) for v in (x, y, x + box, y + box)),
                name("AS"): name(state if ticked and redrawn else "Off"),
                name("AP"): DictionaryObject({name("N"): looks}),
            })  # fmt: skip
            if alone:
                widget[name("FT")] = name("Btn")
                widget[name("T")] = TextStringObject(f"{question['name']}.{n}")
                widget[name("V")] = name(state if ticked else "Off")
            else:
                widget[name("Parent")] = group
            reference = writer._add_object(widget)
            annotations.append(reference)
            kids.append(reference)
    for n, (_, place) in enumerate(blanks):
        widget = DictionaryObject({
            name("Type"): name("Annot"), name("Subtype"): name("Widget"),
            name("Rect"): ArrayObject(FloatObject(v) for v in place),
            name("FT"): name("Tx"), name("T"): TextStringObject(f"Blank{n}"),
            name("V"): TextStringObject(f"answer{n}"),
        })  # fmt: skip
        annotations.append(writer._add_object(widget))
    out = io.BytesIO()
    writer.write(out)
    return Form(out.getvalue(), questions, blanks)


def check_form(case: Form, text: str) -> Found:
    counts: Counter[str] = Counter()
    wrong = []
    for question in case.questions:
        name, options, chosen = question["name"], question["options"], question["chosen"]
        lines = [x for x in text.splitlines() if re.search(rf"\b{name}(?!\d)", x)]
        for line in lines:
            said = {n for n, word in enumerate(options) if re.search(rf"\b{word}\b", line)}
            ticked = "☑" in line or ("☐" not in line and ": Off" not in line)
            other = said - {chosen} if ticked else said & {chosen}
            if other:
                counts["wrong"] += 1
                wrong.append(f"{options} chosen {chosen} {question['kind']}: {line!r}")
            else:
                counts["with label" if said else "no label"] += 1
        if chosen is not None and not any(
            question["states"][chosen] in line and "☐" not in line for line in lines
        ):
            counts["answer lost"] += 1
            wrong.append(f"{question['states'][chosen]} is not said: {lines}")
    for n, (words, _) in enumerate(case.blanks):
        line = next((x for x in text.splitlines() if x.endswith(f"answer{n}")), "")
        others = [w for w, _ in case.blanks if w != words and w in line]
        if f"Blank{n}" not in line:
            counts["answer lost"] += 1
            wrong.append(f"answer{n} is not said")
        elif others or "About you" in line:
            counts["wrong"] += 1
            wrong.append(f"the answer to {words}: {line!r}")
        else:
            counts["with label" if words in line else "no label"] += 1
    return counts, wrong


def _read(raw: bytes) -> str:
    from robothor.engine.file_extract import extract_bytes

    return extract_bytes(raw, "pdf")


def run(seeds: Sequence[int]) -> dict[str, Found]:
    def totals(results: Iterable[Found]) -> Found:
        counts: Counter[str] = Counter()
        wrong: list[str] = []
        for seed, (found, bad) in zip(seeds, results, strict=True):
            counts += found
            counts["files with something wrong"] += bool(bad)
            wrong += [f"seed {seed}: {line}" for line in bad]
        return counts, wrong

    statements, forms = map(statement, seeds), map(form, seeds)
    return {
        "statements": totals(check_statement(case, _read(case.raw)) for case in statements),
        "forms": totals(check_form(case, _read(case.raw)) for case in forms),
    }


def main() -> int:
    found = run(range(int(sys.argv[1]) if len(sys.argv) > 1 else 300))
    for kind, (counts, wrong) in found.items():
        print(kind, dict(sorted(counts.items())))
        for line in wrong[:8]:
            print("  ", line)
    return 1 if any(wrong for _, wrong in found.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
