"""Reading a source that comes as text or PDF (STACK 6.2).

Splitting such a source into requirements needs judgement, so an agent does
it. Everything around that is code: extracting the pages, cutting them into
sections an agent can read in one sitting, and checking that what the agent
hands back is the publisher's text and not its own."""

from __future__ import annotations

import io
import re

from .model import PallasError

SECTION_CHARS = 9000  # about what an agent reads carefully in one job
MARK = "=== page {n} ==="
_MARK = re.compile(r"^=== page \d+ ===$", re.M)


def extract_pdf(content: bytes) -> list[str]:
    """The text of each page of a PDF. Tables, footnotes and numbering do not
    always survive this, which is why nothing read this way is applied
    without a person."""
    from pypdf import PdfReader

    try:
        return [page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages]
    except Exception as e:  # pypdf raises many kinds for a bad file
        raise PallasError("invalid_input", f"not a readable PDF: {e}", "file") from e


def sections(pages: list[str], limit: int = SECTION_CHARS) -> list[dict[str, int]]:
    """Cut pages into runs of whole pages, each short enough for one job."""
    out: list[dict[str, int]] = []
    start, size = 0, 0
    for i, page in enumerate(pages):
        if size and size + len(page) > limit:
            out.append({"first_page": start + 1, "last_page": i})
            start, size = i, 0
        size += len(page)
    if pages:
        out.append({"first_page": start + 1, "last_page": len(pages)})
    return out


def section_text(pages: list[str], section: dict[str, int]) -> str:
    """A section as the agent reads it, each page under a line that names it."""
    return "\n".join(
        f"{MARK.format(n=n)}\n{pages[n - 1].strip()}"
        for n in range(section["first_page"], section["last_page"] + 1)
    )


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _MARK.sub(" ", text).lower())


def ref_order(ref: str) -> list[tuple[int, int | str]]:
    """A key that puts references in the publisher's order: 9.2 before 9.10."""
    return [
        (0, int(p)) if p.isdigit() else (1, p) for p in re.findall(r"\d+|[^\W\d_]+", ref.lower())
    ]


GAP = 60  # words a page break may put in the middle of a clause: a footer and a header
RUN = 3  # the shortest run of words that counts as copied
PIECES = 4  # a clause may be interrupted this many times less one


def containment(material: str, text: str) -> float:
    """How much of `text` is the material's own wording: the share of its
    words that lie in unbroken runs copied from the material, taken in
    order, each run starting soon after the last ended. A clause copied out
    scores 1 even where a page footer fell in the middle of it. A
    paraphrase, or a sentence assembled from words scattered about the
    page, scores low."""
    words, source = _words(text), _words(material)
    if not words:
        return 0.0
    where: dict[str, list[int]] = {}
    for n, w in enumerate(source):
        where.setdefault(w, []).append(n)
    need = min(RUN, len(words))
    covered = pieces = i = 0
    end: int | None = None
    while i < len(words):
        best, at = 0, 0
        for p in where.get(words[i], []):
            if end is not None and not end <= p <= end + GAP:
                continue
            n = 0
            while i + n < len(words) and p + n < len(source) and words[i + n] == source[p + n]:
                n += 1
            if n > best:
                best, at = n, p
        if best >= min(need, len(words) - i):
            covered, pieces, i, end = covered + best, pieces + 1, i + best, at + best
        else:
            i += 1
    share = covered / len(words)
    return share if pieces <= PIECES else min(share, 0.5)
