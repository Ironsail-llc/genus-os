"""Let an agent look at a picture.

The engine could already deliver an image to a model — `session.py` builds a
proper `image_url` content block — but only for two hardcoded tool names,
`desktop_screenshot` and `browser`. Nothing could show the agent a file. The
one other image path in the tree lives inside the PDF handler, which
side-calls a hardcoded Gemini and returns the agent text about the picture
rather than the picture.

Measured cost, 2026-08-25: four WildClawBench Code Intelligence tasks hand
the agent a PNG and ask it to read a grid off it. Genus scored 0 on all four
while the competing harness — same model, GLM 5.2, which is multimodal —
scored 93/88/30/22. Our agent had been writing pixel-inspection code with
PIL and reasoning about arrays through text, because that was the only way
it could "see".

The output convention (`image_base64` + `image_mime`) is what `session.py`
now keys on, so any future tool that produces an image gets the same
treatment without touching the session.

Telling the truth about who looked
----------------------------------
Returning those blocks unconditionally was its own defect, and the operator
found it on 2026-09-15. A text-only model answers an image block with a hard
refusal; `llm_client._call_with_image_fallback` catches that, strips the
blocks and retries — so the agent was handed a caption where the picture had
been and went on believing it had looked. Every result now carries `seen_by`:

* ``primary``      — the blocks are in the result; the agent's own model sees them.
* ``vision-model`` — the model cannot accept images, so the local VLM's
  description is in the result INSTEAD of blocks the client would only strip.
* ``nobody``       — neither worked. Said plainly, with an ``error``, because a
  description nobody produced is the one thing this must never invent.

The capability comes from `model_registry.image_capability`, which answers
``unknown`` for a model nobody has declared. ``unknown`` keeps the blocks (a
multimodal model missing from the curated table must still be shown pictures)
and says so in ``note``.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from robothor.engine.vision_fallback import (
    NO_WORKSPACE_REFUSAL,
    PROVENANCE,
    PROVENANCE_NOTE,
    path_refusal,
    workspace_root,
)

logger = logging.getLogger(__name__)

#: Longest edge, in pixels, that reaches the model. Provider payload limits
#: are real (a 6000px screenshot base64s past several megabytes), but the
#: answer is to downscale rather than refuse: a shrunk image is still a
#: usable one, and an error is a lost capability.
MAX_DIMENSION = 1568

#: Formats worth sending. Checked by DECODING the file, never by extension —
#: a text file named `.png` must not reach a model as an image, and a real
#: PNG named `.dat` should still work.
_MIME_BY_FORMAT = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "GIF": "image/gif",
    "WEBP": "image/webp",
    "BMP": "image/png",
    "TIFF": "image/png",
}

#: Formats a provider will not accept: re-encoded to PNG on the way out.
_REENCODE_TO_PNG = {"BMP", "TIFF", "GIF"}


#: Extensions worth offering when the requested one does not exist. Derived
#: from the formats this tool can actually decode, so the two cannot drift.
_IMAGE_SUFFIXES: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
)


def _same_stem_images(path: Path) -> list[Path]:
    """Images beside `path` sharing its stem, for an extension that missed.

    An agent asking for `figure.png` when the file is `figure.jpg` used to
    get "no such file" and had to recover by guessing. Eleven of the twelve
    Code Intelligence tasks are image tasks, so that recovery was being paid
    for in the category where this harness trails furthest.

    Only real files count — a directory named `assets.jpg` is not an image —
    and the caller substitutes only when exactly one candidate exists. Two
    candidates is a question for the agent, not a coin flip for the tool.

    **Every candidate comes back RESOLVED, and callers depend on it.** Round-2
    review C-2: `iterdir()` yields the literal entry, so
    `<workspace>/holiday.jpg -> <outside>/board_deck.png` named a path inside
    the workspace while being a file outside it. Both tools asked
    `vision_fallback.path_refusal` about that literal path, passed containment,
    and then decoded and uploaded the target — one symlink under a different
    extension walked round the guard in both. Resolving at the two call sites
    would have left the next caller to rediscover it, so the promise is made
    here, where the candidate is produced, and pinned by a test on this
    function.
    """
    parent = path.parent
    if not parent.is_dir():
        return []
    stem = path.stem
    # iterdir, not glob: a stem containing `[` or `*` is a valid filename and
    # a glob pattern, and the two disagree.
    return sorted(
        candidate.resolve(strict=False)
        for candidate in parent.iterdir()
        if candidate.stem == stem
        and candidate.is_file()
        and candidate.suffix.lower() in _IMAGE_SUFFIXES
    )


#: What the local VLM is asked when nobody said what to look for. Literal and
#: insistent: a vision model that decides it "cannot access websites" because
#: the screenshot contains a URL has described nothing.
DEFAULT_VISION_PROMPT = (
    "Describe what you see in this image in detail. Read and transcribe ALL visible text "
    "exactly. Note any URLs, names, numbers, UI elements, or content shown."
)

#: The system prompt for the same call. Moved here from
#: ``engine/telegram_handlers._analyze_photo_bytes`` so one description path
#: serves the inbound channel and the tool, rather than the channel owning a
#: private copy the tool could not reach.
_VISION_SYSTEM = (
    "You are the local vision system. Your ONLY job is to describe what is visible in "
    "images. You MUST always describe image content — never refuse, never say you cannot "
    "access websites or URLs. If you see a URL in an image, READ and REPORT the text — do "
    "not try to visit it. Transcribe ALL visible text exactly as shown. Report people, UI "
    "elements, screenshots, diagrams, app names, domain names, error messages, and any "
    "other visible content. Be literal and precise."
)

#: Seconds the local VLM gets. Generous because a 27B-class model on a busy GPU
#: is slow, bounded because an inbound photo must not hold a chat open forever.
VISION_TIMEOUT_SECONDS = 120.0


def vision_model_name() -> str:
    """Which local model describes pictures, from settings.

    Read through ``get_settings()`` rather than ``os.environ``: the handler this
    moved from read a raw ``OLLAMA_URL`` and a hardcoded model id, so the
    instance's declared vision model was ignored by the one path that used it
    most.
    """
    try:
        from robothor.settings import get_settings

        return str(get_settings().ollama.vision_model or "")
    except Exception:  # noqa: BLE001 - a description must not depend on config loading
        return ""


async def describe_image_bytes(
    data: bytes,
    prompt: str = "",
    *,
    timeout: float = VISION_TIMEOUT_SECONDS,
) -> str:
    """The local vision model's description of *data*, or raise.

    Raises rather than returning an error string: a caller that cannot tell a
    description from a failure will eventually show the failure to the operator
    as though it were what the picture contains. ``view_image`` catches this and
    answers ``seen_by: "nobody"``.
    """
    import httpx

    from robothor.engine.endpoints import (
        inference_profile,
        is_endpoint_model,
        service_class_headers_for_url,
        vision_endpoint_config,
    )
    from robothor.settings import get_settings

    settings = get_settings()
    model = str(settings.ollama.vision_model or "")
    b64 = base64.b64encode(data).decode("ascii")

    ep = vision_endpoint_config(model)
    if ep is not None:
        base_url, ep_model, api_key = ep
        chosen_model = ep_model or model
        if not chosen_model:
            raise RuntimeError("no vision model is configured (ROBOTHOR_VISION_MODEL)")
        mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
        openai_payload: dict[str, Any] = {
            "model": chosen_model,
            "messages": [
                {"role": "system", "content": _VISION_SYSTEM},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt or DEFAULT_VISION_PROMPT},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                    ],
                },
            ],
            "temperature": 0.1,
            "max_tokens": 1024,
        }
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        headers.update(service_class_headers_for_url(base_url))
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                json=openai_payload,
                headers=headers,
            )
            response.raise_for_status()
            choices = response.json().get("choices") or []
            content = str(
                ((choices[0].get("message") or {}).get("content") if choices else "") or ""
            ).strip()
        if not content:
            raise RuntimeError("the vision model returned nothing")
        return content

    if is_endpoint_model(model):
        raise RuntimeError(
            f"vision model {model!r} is unavailable under inference profile "
            f"{inference_profile().value!r}"
        )

    if not model:
        raise RuntimeError("no local vision model is configured (ROBOTHOR_VISION_MODEL)")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _VISION_SYSTEM},
            {
                "role": "user",
                "content": prompt or DEFAULT_VISION_PROMPT,
                "images": [b64],
            },
        ],
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 1024, "num_gpu": 999},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(f"{settings.ollama.base_url}/api/chat", json=payload)
        response.raise_for_status()
        content = str((response.json().get("message") or {}).get("content") or "").strip()
    if not content:
        raise RuntimeError("the local vision model returned nothing")
    return content


def _capability_for_caller() -> tuple[str, str]:
    """``(model id, "accepts"|"rejects"|"unknown")`` for whoever is asking.

    The model is the one the current task is dialling, recorded by
    ``llm_client`` at the moment of the call. Nothing is inferred from the
    manifest here on purpose: reading the fleet chain would make a tool result
    depend on files outside the run, and a test or a benchmark would answer
    differently from production for reasons nobody could see.
    """
    from robothor.engine.model_registry import active_model, image_capability

    model = active_model()
    return model, image_capability(model)


class UnsupportedImageError(ValueError):
    """This file cannot be turned into something a model may be shown.

    Carries the exact sentence the tool returns, so the two callers of
    :func:`prepare_image_bytes` cannot drift into two different refusals for
    the same file.
    """


@dataclass(frozen=True)
class PreparedImage:
    """The bytes a model gets, plus what was done to them on the way.

    Extracted from ``view_image`` when ``analyze_image`` arrived: the size and
    format rules are the ones a provider actually enforces, and a second
    implementation of them is a second set of files that silently fail to
    reach a model.
    """

    data: bytes
    mime: str
    width: int
    height: int
    original_width: int
    original_height: int

    @property
    def downscaled(self) -> bool:
        return (self.width, self.height) != (self.original_width, self.original_height)


def prepare_image_bytes(path: Path) -> PreparedImage:
    """*path* decoded, size-limited and re-encoded if the format needs it.

    Raises :class:`UnsupportedImageError` for a file no model will accept, and lets
    Pillow's own exceptions out for a file that is not an image at all — the
    two callers report them differently and neither should have to guess which
    happened.
    """
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - Pillow ships with the image extra
        raise UnsupportedImageError("Pillow is not installed — cannot read images") from exc

    with Image.open(path) as img:
        img.load()
        fmt = (img.format or "").upper()
        mime = _MIME_BY_FORMAT.get(fmt)
        if mime is None:
            raise UnsupportedImageError(f"unsupported image format: {fmt or 'unknown'}")

        original = img.size
        # Typed as the base Image, not ImageFile: `resize` returns the
        # former, and LANCZOS moved to the Resampling enum in Pillow 10.
        work: Image.Image = img
        if max(original) > MAX_DIMENSION:
            scale = MAX_DIMENSION / max(original)
            work = img.resize(
                (max(1, int(original[0] * scale)), max(1, int(original[1] * scale))),
                Image.Resampling.LANCZOS,
            )

        if fmt in _REENCODE_TO_PNG or work is not img:
            buf = io.BytesIO()
            # Alpha and palette modes do not survive every encoder; RGB is
            # the safe common denominator for anything being re-encoded.
            work.convert("RGB").save(buf, format="PNG")
            data = buf.getvalue()
            mime = "image/png"
        else:
            data = path.read_bytes()

        return PreparedImage(
            data=data,
            mime=mime,
            width=work.size[0],
            height=work.size[1],
            original_width=original[0],
            original_height=original[1],
        )


async def _describe_instead(
    result: dict[str, Any],
    data: bytes,
    mime: str,
    model: str,
    path: Path,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Fill *result* from the vision ladder, for a primary that cannot see.

    Extracted from ``view_image`` when the remote rung arrived: the branch is
    now two outcomes with three reasons between them, and a handler that ends
    in a nested try is a handler nobody reads to the bottom.

    ``seen_by`` stays ``vision-model`` on either rung — rule 18 of the
    instruction contract names those three values and an agent reading
    ``seen_by`` is asking "did I look, or was I told", not "which GPU". Which
    model answered is ``backend`` plus ``model``, in the same spelling
    ``analyze_image`` uses.
    """
    from robothor.engine.vision_fallback import NoVisionBackendError, describe_with_fallback

    try:
        described = await describe_with_fallback(data, mime, str(args.get("prompt") or ""))
    except NoVisionBackendError as exc:
        logger.warning("no vision backend could describe %s: %s", path.name, exc)
        result["seen_by"] = "nobody"
        result["error"] = (
            f"{model or 'this model'} cannot accept images and no vision model could "
            f"look instead ({'; '.join(exc.reasons)}). Nobody has looked at "
            f"{path.name}. Inspect it programmatically — e.g. Pillow via exec — "
            "or say plainly that you could not see it."
        )
        return result

    result["seen_by"] = "vision-model"
    result["backend"] = described.backend
    result["model"] = described.model
    result["description"] = described.text
    result["provenance"] = PROVENANCE
    result["provenance_note"] = PROVENANCE_NOTE
    if described.tokens:
        result["tokens"] = described.tokens
    if described.cost_usd:
        # The runner adds a tool result's `cost_usd` to the run total, so a
        # paid fallback that reported nothing would spend money invisibly.
        result["cost_usd"] = round(described.cost_usd, 6)
    result["note"] = (
        f"{model or 'this model'} cannot accept images, so this is the "
        f"{described.backend} vision model"
        + (f" ({described.model})" if described.model else "")
        + "'s description rather than the picture itself. Treat it as a second-hand "
        "account: if a detail decides the task, read the file programmatically to "
        "confirm it."
    )
    return result


async def view_image(args: dict[str, Any], ctx: Any = None) -> dict[str, Any]:
    """Return an image file as content the agent's own model can see.

    Takes `(args, ctx)` because that is how `dispatch._execute_tool` calls
    every handler. A one-argument version passed its unit tests and then
    raised `TypeError` on the first real call — the tests were calling it
    directly, in a shape production never uses.
    """
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        return {"error": "path is required"}

    # The two guards `analyze_image` has always applied to the same bytes, from
    # the same helper (round-1 review I-4). Before this, a file under the
    # instance's secrets directory and a file outside every workspace were both
    # readable here — and with the remote rung they leave the box. Asked BEFORE
    # anything reads or decodes the file, and on the RESOLVED path, so a
    # symlink out of the tree is caught.
    root = workspace_root(str(getattr(ctx, "workspace", "") or ""))
    if root is None:
        return {"error": NO_WORKSPACE_REFUSAL}
    try:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            # Relative to the workspace, as the sibling tool resolves it — not
            # to whatever the process happens to have as its working directory.
            path = root / path
        path = path.resolve(strict=False)
    except ValueError:
        # A NUL byte, or anything else the OS cannot spell as a path.
        # `Path.is_file()` used to swallow these and answer "no such file";
        # resolving raises, and an unhandled exception leaving a handler is a
        # failure the dispatcher has to classify rather than a refusal the
        # agent can read (round-2 review M-8).
        return {"error": f"no such file: {raw_path!r} is not a usable path"}
    refused = path_refusal(path, root, Path(raw_path).name)
    if refused:
        return {"error": refused}

    # `resolved_from` is the path the agent ASKED FOR, and `path` is the file
    # that was read. It used to be the other way round — set to the substitute,
    # which is `path`, so the field was identical to its neighbour on every row
    # it appeared on and said nothing. `analyze_image` shipped the useful
    # reading; two sibling tools with the same key and opposite meanings is how
    # an agent reads "this is the file I got" off the one field that exists to
    # tell it otherwise.
    resolved_from: str | None = None
    if not path.is_file():
        siblings = _same_stem_images(path)
        if len(siblings) == 1:
            resolved_from = str(path)
            path = siblings[0]
            # The substitute is a different file, so it is asked the same
            # questions. It shares a directory with the original, so only the
            # secret-path name rule can fire here — but asking both is what
            # keeps the two call sites from drifting.
            refused = path_refusal(path, root, path.name)
            if refused:
                return {"error": refused}
        elif siblings:
            names = ", ".join(sorted(s.name for s in siblings))
            return {
                "error": (
                    f"no such file: {raw_path} — several images share that name "
                    f"({names}). Ask for the one you want."
                )
            }
        else:
            return {"error": f"no such file: {raw_path}"}

    try:
        prepared = prepare_image_bytes(path)
    except UnsupportedImageError as e:
        return {"error": str(e)}
    except Exception as e:  # Pillow raises a wide family on malformed input
        return {"error": f"could not read as an image: {type(e).__name__}: {e}"}

    data = prepared.data
    model, capability = _capability_for_caller()
    result: dict[str, Any] = {
        "width": prepared.width,
        "height": prepared.height,
        "path": str(path),
        "resolved_from": resolved_from,
    }
    if capability == "rejects":
        # No blocks. The client would strip them and the agent would be
        # told it looked at something it never saw.
        result["primary_model"] = model
        return await _describe_instead(result, data, prepared.mime, model, path, args)

    result["primary_model"] = model
    result["model"] = model
    # Provenance describes an ANSWER, so it rides exactly where there is one
    # (round-1 review M-1). It used to be set before the rung was chosen, so a
    # `seen_by: nobody` result carried "answers come from the model looking at
    # the image content" beside an error saying nobody looked — while the
    # earlier refusals carried none at all.
    result["provenance"] = PROVENANCE
    result["provenance_note"] = PROVENANCE_NOTE
    result["image_base64"] = base64.b64encode(data).decode("ascii")
    result["image_mime"] = prepared.mime
    result["seen_by"] = "primary"
    # Notes ACCUMULATE. Each of these used to assign `note` outright,
    # so a substituted file that was also downscaled reported only the
    # downscale and the agent never learned it had been handed a
    # different file from the one it asked for.
    notes: list[str] = []
    if capability == "unknown":
        notes.append(
            f"{model or 'the current model'} is not confirmed to accept images. If "
            "the picture does not appear, call view_image again — the refusal is "
            "recorded and you will be given the local description instead."
        )
    if resolved_from:
        # `path.name`, not `resolved_from` — with `resolved_from` now meaning
        # "what you asked for", reading the name out of it would say "x.png
        # does not exist; read x.png instead".
        notes.append(f"{raw_path} does not exist; read {path.name} instead, which shares its name")
    if prepared.downscaled:
        result["original_width"] = prepared.original_width
        result["original_height"] = prepared.original_height
        notes.append(
            f"downscaled from {prepared.original_width}x{prepared.original_height} to fit "
            f"the {MAX_DIMENSION}px limit — fine detail may be lost"
        )
    if notes:
        result["note"] = " ".join(notes)
    return result


async def analyze_image(args: dict[str, Any], ctx: Any = None) -> dict[str, Any]:
    """Answer one question about many images, OUT of the agent's own context.

    The counterpart to ``view_image``, and the reason both exist: this one
    never returns a picture. Each image is sent to the vision backend on its
    own, concurrently, and only the text answer comes back — so an agent can
    afford to ask about a hundred files, which is the difference between 0.28
    and 0.99 on the benchmark task that measured it. See
    :mod:`robothor.engine.vision_batch`.
    """
    from robothor.engine.vision_batch import analyze_images

    return await analyze_images(
        paths=args.get("paths"),
        question=str(args.get("question") or ""),
        detail=str(args.get("detail") or ""),
        choices=args.get("choices"),
        max_concurrency=args.get("max_concurrency"),
        workspace=str(getattr(ctx, "workspace", "") or ""),
        run_id=str(getattr(ctx, "run_id", "") or ""),
    )


HANDLERS: dict[str, Any] = {"view_image": view_image, "analyze_image": analyze_image}
