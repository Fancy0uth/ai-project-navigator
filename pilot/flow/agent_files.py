"""Bounded, read-only text extraction for attachments already authorized by the caller."""

import json
import os
import re
import subprocess
import sys
from codecs import getincrementaldecoder
from hashlib import sha256
from io import StringIO
from pathlib import Path
from threading import BoundedSemaphore
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZipError

from django.core.cache.backends.locmem import LocMemCache

from . import agent_pdf

MAX_FILE = 12 * 1024 * 1024
MAX_XML = 2 * 1024 * 1024
MAX_TEXT = 4200
MAX_SLIDES = 24
UNREAD = "附件已收到，正文未核对，请人工查阅原件。"
PARTIAL = "仅摘录部分正文，其余内容未核对。"
_pdf_slots = BoundedSemaphore(2)
_pdf_previews = LocMemCache("pilot-pdf-preview", {"TIMEOUT": 120, "OPTIONS": {"MAX_ENTRIES": 32}})


def _pdf(stream):
    # The caller already checked this version's download permissions. Cache
    # only the bounded preview by immutable storage key AND file contents.
    raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE or not raw.startswith(b"%PDF-"):
        return [], True
    key = sha256(str(stream.name).encode() + b"\0")
    key.update(raw)
    token = key.hexdigest()
    cached = _pdf_previews.get(token)
    if cached is not None:
        return cached
    if not _pdf_slots.acquire(blocking=False):
        return [], True
    try:
        process = subprocess.run(
            [sys.executable, "-I", "-B", agent_pdf.__file__],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        result = ([], True)
        if not process.returncode and len(process.stdout) < 64 * 1024:
            parts, partial = json.loads(process.stdout)
            result = ([(page, text) for page, text in parts], partial)
        _pdf_previews.set(token, result)
        return result
    except subprocess.TimeoutExpired:
        _pdf_previews.set(token, ([], True), timeout=30)
        return [], True
    finally:
        _pdf_slots.release()


def _xml(archive, name, remaining):
    entry = archive.getinfo(name)
    if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or entry.file_size > remaining[0]:
        raise ValueError
    with archive.open(entry) as stream:
        raw = stream.read(remaining[0] + 1)
    remaining[0] -= len(raw)
    if remaining[0] < 0 or len(raw) != entry.file_size:
        raise ValueError
    text = raw.decode("utf-8-sig")
    # Accept only simple Office XML. Avoid expanding DTDs or resolving references.
    if "\x00" in text or "<!" in text:
        raise ValueError
    # Reject pathological nesting and excessive markup before walking Office
    # paragraphs. Keeping the traversal bounded also protects the web worker.
    depth = nodes = 0
    events = ElementTree.iterparse(StringIO(text), events=("start", "end"))
    for event, _ in events:
        if event == "start":
            depth += 1
            nodes += 1
            if depth > 48 or nodes > 60000:
                raise ValueError
        else:
            depth -= 1
    return events.root


def _paragraphs(root):
    for p in root.iterfind(".//{*}p"):
        text = "".join(node.text or "" for node in p.iterfind(".//{*}t")).strip()
        if text:
            yield text


def _office(stream, suffix):
    budget = [MAX_XML]
    with ZipFile(stream) as archive:
        names = archive.namelist()
        if len(names) > 1200 or len(set(names)) != len(names):
            raise ValueError
        if suffix == ".docx":
            body = _xml(archive, "word/document.xml", budget)
            text = "\n".join(_paragraphs(body))
            return [("正文摘录", text[:MAX_TEXT])] if text else [], len(text) > MAX_TEXT

        # PowerPoint slide file names do not necessarily match presentation order.
        manifest = _xml(archive, "ppt/presentation.xml", budget)
        rels = _xml(archive, "ppt/_rels/presentation.xml.rels", budget)
        targets = {
            item.get("Id"): item.get("Target", "")
            for item in rels
            if item.get("TargetMode", "Internal") == "Internal"
        }
        slides = manifest.findall("./{*}sldIdLst/{*}sldId")
        pages, partial, space = [], len(slides) > MAX_SLIDES, MAX_TEXT
        for index, slide in enumerate(slides[:MAX_SLIDES], 1):
            relation = next(value for key, value in slide.attrib.items() if key.endswith("}id"))
            target = targets[relation].removeprefix("/ppt/")
            if not re.fullmatch(r"slides/slide[0-9]+\.xml", target):
                raise ValueError
            page = _xml(archive, "ppt/" + target, budget)
            text = "\n".join(_paragraphs(page))
            if not text:
                partial = True
                continue
            pages.append((f"第 {index} 页", text[:space]))
            space -= len(text)
            if space <= 0:
                partial = partial or space < 0 or index < len(slides)
                break
        return pages, partial


def extract_text(attachment):
    """Return ([(location, text)], warning). Never claim an unread file is missing."""
    suffix = Path(attachment.original_name).suffix.lower()
    try:
        with attachment.file.open("rb") as stream:
            if not 0 < stream.size <= MAX_FILE:
                return [], UNREAD
            if suffix in (".txt", ".md"):
                raw = stream.read(64 * 1024 + 4)
                if b"\0" in raw:
                    return [], UNREAD
                # A read limit can fall in the middle of a UTF-8 code point.
                text = getincrementaldecoder("utf-8-sig")().decode(raw, final=len(raw) == stream.size).strip()
                parts = [("正文摘录", text[:MAX_TEXT])] if text else []
                partial = len(text) > MAX_TEXT or len(raw) < stream.size
            elif suffix in (".docx", ".pptx"):
                parts, partial = _office(stream, suffix)
            elif suffix == ".pdf":
                parts, partial = _pdf(stream)
            else:
                return [], UNREAD
    except (
        OSError,
        ValueError,
        RuntimeError,
        EOFError,
        BadZipFile,
        ZipError,
        ElementTree.ParseError,
        KeyError,
        IndexError,
        StopIteration,
        OverflowError,
    ):
        return [], UNREAD
    return parts, (PARTIAL if partial else "") if parts else UNREAD
