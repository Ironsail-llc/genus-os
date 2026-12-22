"""PDF analysis tool handler.

Names no model: a document goes only to the models this instance configures.
A question over extracted text walks the fleet's chain; a scanned page goes to
the vision backend ``analyze_image`` uses.
"""

from __future__ import annotations

import asyncio
import io
import time
from typing import TYPE_CHECKING, Any

# Dial through the credential pool. A direct litellm call lets the SDK
# resolve the provider key from the environment, which on 2026-08-27 meant
# this path kept hammering a credential the pool had already retired and
# could not rotate to a spare. No-op for unpooled providers.
from robothor.engine.pooled_completion import acompletion as pooled_acompletion
from robothor.engine.vision_fallback import remote_answer, resolve_backend, safe_backend_message

if TYPE_CHECKING:
    from robothor.engine.tools.dispatch import ToolContext

HANDLERS: dict[str, Any] = {}

#: Time for all the model work of one call: the whole chain for a question,
#: all pages together for a scan. Inside the default 120 s tool timeout, so a
#: slow model still leaves the agent a result with the extracted text.
MODEL_BUDGET_SECONDS = 90.0

#: Scanned pages one call sends to the vision model.
MAX_SCANNED_PAGES = 3


def _parse_page_range(spec: str | None, total: int, max_pages: int = 10) -> list[int]:
    """Parse a page range specification into a list of 0-based indices."""
    if not spec:
        return list(range(min(total, max_pages)))

    indices: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            start, end = part.split("-", 1)
            start_i = max(0, int(start) - 1)
            end_i = min(total, int(end))
            indices.update(range(start_i, end_i))
        else:
            i = int(part) - 1
            if 0 <= i < total:
                indices.add(i)

    return sorted(indices)[:max_pages]


async def _ask_about_text(text: str, query: str) -> str:
    """The first answer from the fleet's model chain. Raises when there is none."""
    from robothor.engine.llm_client import fleet_model_chain, short_answer_kwargs
    from robothor.engine.runtime.deadlines import RuntimeDeadlineError
    from robothor.engine.runtime.provider_budget import DurableStopError

    # Reads the manifest directory: off the loop.
    chain = await asyncio.to_thread(fleet_model_chain)
    if not chain:
        raise RuntimeError(
            "no model is configured to answer the question. Set the fleet's default "
            "model or ROBOTHOR_LAST_RESORT_MODEL."
        )
    messages = [
        {
            "role": "system",
            "content": "Answer the question based on the PDF content provided.",
        },
        {"role": "user", "content": f"PDF Content:\n{text}\n\nQuestion: {query}"},
    ]
    # An equal share each, but at least a third: on a long chain a slow, healthy
    # primary matters more than the tail getting a turn.
    share = max(MODEL_BUDGET_SECONDS / len(chain), MODEL_BUDGET_SECONDS / 3)
    deadline = time.monotonic() + MODEL_BUDGET_SECONDS
    failure = ""
    for model in chain:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            async with asyncio.timeout(min(share, remaining)):
                response = await pooled_acompletion(
                    model=model,
                    messages=messages,
                    temperature=0.1,
                    **short_answer_kwargs(model, 2000),
                )
            answer = str(response.choices[0].message.content or "").strip()
        except (DurableStopError, RuntimeDeadlineError):
            # The run was told to stop; the next model is not a way round that.
            raise
        except Exception as e:  # noqa: BLE001 - the next model is the point
            failure = f"{model} failed ({type(e).__name__}: {safe_backend_message(e)})"
            continue
        if answer:
            return answer
        failure = f"{model} returned nothing"
    raise RuntimeError(failure)


def _page_jpeg(page: Any) -> bytes | None:
    """The first real image on ``page`` as a JPEG, or None when it has none.

    Decoded and re-encoded, because a PDF stores raw samples and formats no
    provider reads, and a strict one refuses bytes that are not the type the
    request names.
    """
    from PIL import Image

    from robothor.engine.tools.handlers.images import MAX_DIMENSION

    embedded = next((x for x in page.images if len(x.data) > 100), None)
    if embedded is None:
        return None
    with Image.open(io.BytesIO(embedded.data)) as img:
        scan = img.convert("RGB")
    scan.thumbnail((MAX_DIMENSION, MAX_DIMENSION))
    buf = io.BytesIO()
    scan.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _scanned_page_images(
    reader: Any, page_indices: list[int]
) -> list[tuple[int, bytes | Exception]]:
    """``(page number, JPEG)`` for each scanned page, up to ``MAX_SCANNED_PAGES``.

    A page whose image cannot be decoded carries the exception instead, so it
    is reported in its place and the readable pages are still read. Blocking:
    run in a thread.
    """
    import PIL.Image  # noqa: F401 - a missing Pillow is the caller's ImportError, not a bad page

    found: list[tuple[int, bytes | Exception]] = []
    readable = 0
    for i in page_indices[:5]:
        try:
            jpeg = _page_jpeg(reader.pages[i])
        except Exception as e:  # noqa: BLE001 - decoders raise many types on a bad stream
            found.append((i + 1, e))
            continue
        if jpeg is None:
            continue
        found.append((i + 1, jpeg))
        readable += 1
        if readable == MAX_SCANNED_PAGES:
            break
    return found


async def _read_scanned_pages(
    pages: list[tuple[int, bytes | Exception]], question: str
) -> dict[str, Any]:
    """What the instance's vision model reads on each page, or an ``error``.

    One call per page, together, each answer under its page number. A page that
    failed says so in place; only when every page failed is the result an error.
    """
    undecoded = [data for _, data in pages if isinstance(data, Exception)]
    if len(undecoded) == len(pages):
        why = f"{type(undecoded[0]).__name__}: {safe_backend_message(undecoded[0])}"
        return {"error": f"The scanned pages in this PDF could not be decoded ({why})."}
    backend, refusal = resolve_backend()
    if backend is None:
        return {"error": refusal}

    async def look(data: bytes | Exception) -> tuple[str, int, float]:
        if isinstance(data, Exception):
            raise data
        async with asyncio.timeout(MODEL_BUDGET_SECONDS):
            if backend.kind == "remote":
                return await remote_answer(
                    backend, data, "image/jpeg", question, "high", MODEL_BUDGET_SECONDS
                )
            from robothor.engine.tools.handlers.images import describe_image_bytes

            text = await describe_image_bytes(data, question, timeout=MODEL_BUDGET_SECONDS)
            return text, 0, 0.0

    looks = await asyncio.gather(*(look(data) for _, data in pages), return_exceptions=True)
    sections: list[str] = []
    failures: list[str] = []
    tokens, cost = 0, 0.0
    for (number, _), outcome in zip(pages, looks, strict=True):
        if isinstance(outcome, BaseException):
            why = f"{type(outcome).__name__}: {safe_backend_message(outcome)}"
            failures.append(why)
            sections.append(f"[Page {number}]\n(not read: {why})")
            continue
        sections.append(f"[Page {number}]\n{outcome[0]}")
        tokens += outcome[1]
        cost += outcome[2]
    if len(failures) == len(pages):
        error = (
            f"Vision analysis failed: the {backend.kind} vision model "
            f"({backend.model}) could not read the pages ({failures[0]})."
        )
        if backend.note:
            error += f" Note: {backend.note}"
        elif backend.kind == "local":
            # ROBOTHOR_VISION_MODEL has a default, so an instance that set
            # neither lands here rather than on the refusal above.
            error += (
                " An instance with no local vision model needs ROBOTHOR_VISION_REMOTE_MODEL set."
            )
        return {"error": error}

    result: dict[str, Any] = {"ai_analysis": "\n\n".join(sections), "model": backend.model}
    if backend.note:
        result["note"] = backend.note
    if tokens:
        result["tokens"] = tokens
    if cost:
        # The runner adds a tool result's `cost_usd` to the run total.
        result["cost_usd"] = round(cost, 6)
    return result


async def _handle_analyze_pdf(
    args: dict[str, Any],
    ctx: ToolContext,
) -> dict[str, Any]:
    """Analyze a PDF: fast-path text extraction, slow-path vision AI."""
    from pathlib import Path

    path_str = args.get("path", "")
    query = args.get("query")
    pages_spec = args.get("pages")
    workspace = ctx.workspace

    if not path_str:
        return {"error": "No path provided"}

    max_pdf_size = 50 * 1024 * 1024  # 50MB

    # Resolve path (workspace-relative or absolute)
    path = Path(path_str)
    if not path.is_absolute() and workspace:
        path = Path(workspace) / path

    # Path traversal protection
    resolved = path.resolve()
    if workspace:
        workspace_resolved = Path(workspace).resolve()
        if not resolved.is_relative_to(workspace_resolved):
            return {"error": "Path must be within workspace"}

    if not resolved.exists():
        return {"error": f"File not found: {path}"}
    if not str(resolved).lower().endswith(".pdf"):
        return {"error": "File is not a PDF"}
    if resolved.stat().st_size > max_pdf_size:
        return {"error": f"PDF exceeds {max_pdf_size // (1024 * 1024)}MB limit"}

    try:
        import pypdf

        raw_bytes = resolved.read_bytes()
        reader = pypdf.PdfReader(io.BytesIO(raw_bytes))
        total_pages = len(reader.pages)

        # Parse page range
        page_indices = _parse_page_range(pages_spec, total_pages, max_pages=10)

        # Fast path: text extraction
        text_pages = []
        for i in page_indices:
            text = reader.pages[i].extract_text() or ""
            if text.strip():
                text_pages.append(f"[Page {i + 1}]\n{text}")

        if text_pages and not query:
            return {
                "pages_analyzed": len(page_indices),
                "page_count": total_pages,
                "text_content": "\n\n".join(text_pages)[:8000],
            }

        if text_pages and query:
            text_content = "\n\n".join(text_pages)[:6000]
            try:
                # litellm is imported by pooled_acompletion; an ImportError
                # still lands in this same handler.
                ai_answer = await _ask_about_text(text_content, str(query))
                return {
                    "pages_analyzed": len(page_indices),
                    "page_count": total_pages,
                    "text_content": text_content[:4000],
                    "ai_analysis": ai_answer,
                }
            except Exception as e:
                return {
                    "pages_analyzed": len(page_indices),
                    "page_count": total_pages,
                    "text_content": text_content[:8000],
                    "ai_analysis_error": safe_backend_message(e),
                }

        # Slow path: image-based PDF
        try:
            page_images = await asyncio.to_thread(_scanned_page_images, reader, page_indices)
            if not page_images:
                return {
                    "pages_analyzed": len(page_indices),
                    "page_count": total_pages,
                    "text_content": "[No extractable text or images found in this PDF]",
                }

            prompt = query or "Extract and describe all text and content from this PDF page."
            read = await _read_scanned_pages(page_images, str(prompt))
            return {
                "pages_analyzed": 0 if "error" in read else len(page_indices),
                "page_count": total_pages,
                **read,
            }

        except ImportError:
            return {
                "pages_analyzed": 0,
                "page_count": total_pages,
                "text_content": "[Image-based PDF — install Pillow for vision analysis]",
            }
        except Exception as e:
            return {
                "pages_analyzed": 0,
                "page_count": total_pages,
                "error": f"Vision analysis failed: {e}",
            }

    except ImportError:
        return {"error": "pypdf not installed — install with: pip install pypdf"}
    except Exception as e:
        return {"error": f"PDF analysis failed: {e}"}


HANDLERS["analyze_pdf"] = _handle_analyze_pdf
