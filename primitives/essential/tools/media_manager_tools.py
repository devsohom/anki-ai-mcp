"""Non-destructive Anki media inspection, transformation and replacement tools."""
from __future__ import annotations

from typing import Annotated, Any, Literal
from pathlib import Path
from io import BytesIO
import base64
import hashlib
import os

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col
from ....media_validators import (
    sanitize_media_filename,
    validate_media_filename_type,
)
from ....config import Config
from .store_media_file_tool import _get_file_bytes, _load_config


def _note_ids_for_deck(col: Any, deck: str, limit: int) -> list[int]:
    if deck:
        if col.decks.by_name(deck) is None:
            raise HandlerError(f"Deck '{deck}' not found", code="not_found", deck_name=deck)
        from anki.collection import SearchNode
        query = col.build_search_string(SearchNode(deck=deck))
    else:
        query = ""
    return list(col.find_notes(query))[:limit]


def _references(value: str) -> set[str]:
    import re
    from html import unescape

    found = set(re.findall(r"""(?i)(?:src|href)\s*=\s*["']([^"']+)["']""", value or ""))
    found.update(re.findall(r"\[sound:([^\]]+)\]", value or "", flags=re.I))
    names = set()
    for item in found:
        item = unescape(item).strip()
        if not item or item.startswith(("http://", "https://", "data:", "blob:")):
            continue
        names.add(item.replace("\\", "/").rsplit("/", 1)[-1])
    return names


@Tool(
    "get_media_file",
    "Read a media file from Anki's collection.media folder and return base64 data for inspection "
    "or transfer. The default size cap is 512 KiB to prevent oversized MCP responses.",
    title="Get Media File",
)
def get_media_file(
    filename: Annotated[str, Field(description="Exact media filename")],
    max_bytes: Annotated[int, Field(description="Maximum file size to return (1-1048576 bytes)")] = 524288,
) -> dict[str, Any]:
    if not 1 <= max_bytes <= 1048576:
        raise HandlerError("max_bytes must be between 1 and 1048576", code="validation_error")
    filename = sanitize_media_filename(filename)
    col = get_col()
    path = Path(col.media.dir()) / filename
    if not path.is_file():
        raise HandlerError(f"Media file not found: {filename}", code="not_found")
    size = path.stat().st_size
    if size > max_bytes:
        raise HandlerError(
            f"Media file is {size} bytes, above the requested cap of {max_bytes}",
            hint="Increase max_bytes up to 1048576 or use a compressed/optimised copy.",
            code="limit_exceeded",
            size=size,
            max_bytes=max_bytes,
        )
    data = path.read_bytes()
    return {
        "filename": filename,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "mime_type": __import__("mimetypes").guess_type(filename)[0] or "application/octet-stream",
        "data": base64.b64encode(data).decode("ascii"),
        "encoding": "base64",
    }


@Tool(
    "replace_note_media",
    "Replace a media reference in exactly one note field. The new file is stored first, then "
    "the field reference is updated. The old media file is deliberately retained for recovery. "
    "Accepts base64 data, a local path or a public URL using the same media security rules as store_media_file.",
    title="Replace Note Media",
    write=True,
    open_world_hint=True,
)
def replace_note_media(
    note_id: Annotated[int, Field(description="Note ID containing the media reference")],
    field_name: Annotated[str, Field(description="Exact field name containing the old media filename")],
    old_filename: Annotated[str, Field(description="Exact old media filename to replace")],
    new_filename: Annotated[str, Field(description="Filename to store the replacement as")],
    data: Annotated[str | None, Field(description="Base64-encoded replacement file; mutually exclusive with path/url")] = None,
    path: Annotated[str | None, Field(description="Local path to replacement file; mutually exclusive with data/url")] = None,
    url: Annotated[str | None, Field(description="Public HTTP(S) URL for replacement file; mutually exclusive with data/path")] = None,
) -> dict[str, Any]:
    if sum(value is not None for value in (data, path, url)) != 1:
        raise HandlerError("Provide exactly one of data, path or url", code="validation_error")
    if note_id <= 0 or not field_name.strip():
        raise HandlerError("note_id and field_name are required", code="validation_error")
    old_filename = sanitize_media_filename(old_filename)
    new_filename = sanitize_media_filename(new_filename)
    col = get_col()
    try:
        note = col.get_note(note_id)
    except Exception:
        raise HandlerError(f"Note {note_id} was not found", code="not_found")
    if field_name not in note.keys():
        raise HandlerError(f"Field '{field_name}' does not exist on note {note_id}", code="not_found")
    original_value = note[field_name]
    occurrence_count = original_value.count(old_filename)
    if occurrence_count == 0:
        raise HandlerError(
            f"Field '{field_name}' does not reference '{old_filename}'",
            hint="Read the complete field with notes_info and pass the exact existing filename.",
            code="not_found",
        )
    if occurrence_count > 1:
        raise HandlerError(
            f"Field '{field_name}' contains '{old_filename}' {occurrence_count} times",
            hint="Use a more specific media replacement workflow so the intended occurrence is unambiguous.",
            code="ambiguous_match",
            occurrence_count=occurrence_count,
        )
    config = _load_config()
    validate_media_filename_type(new_filename, allowed_types=config.media_allowed_types or None)
    file_bytes, source_type = _get_file_bytes(data, path, url, new_filename, config)
    if not file_bytes:
        raise HandlerError("Replacement media file is empty")
    if len(file_bytes) > 20 * 1024 * 1024:
        raise HandlerError("Replacement media file exceeds 20 MiB", code="limit_exceeded")
    actual_filename = col.media.write_data(new_filename, file_bytes)
    note[field_name] = original_value.replace(old_filename, actual_filename, 1)
    col.update_note(note)
    return {
        "note_id": note_id,
        "field_name": field_name,
        "old_filename": old_filename,
        "new_filename": actual_filename,
        "source_type": source_type,
        "bytes_stored": len(file_bytes),
        "replacements": 1,
        "old_file_retained": True,
        "message": "Replacement stored and note field updated. The old media file has not been deleted.",
    }


@Tool(
    "media_audit",
    "Audit media references across a deck or the whole collection. Detects missing files, unused "
    "files, duplicate file contents and unusually large assets. Read-only; note inspection is capped.",
    title="Media Audit",
)
def media_audit(
    deck: Annotated[str, Field(description="Optional deck; empty audits the whole collection")] = "",
    max_notes: Annotated[int, Field(description="Maximum notes to inspect (1-10000)")] = 5000,
    large_file_bytes: Annotated[int, Field(description="Flag files at least this large")] = 2000000,
) -> dict[str, Any]:
    if not 1 <= max_notes <= 10000 or large_file_bytes < 1:
        raise HandlerError("Invalid max_notes or large_file_bytes", code="validation_error")
    col = get_col()
    note_ids = _note_ids_for_deck(col, deck, max_notes)
    referenced: set[str] = set()
    for nid in note_ids:
        try:
            note = col.get_note(nid)
        except Exception:
            continue
        for value in note.fields:
            referenced.update(_references(value))
    media_dir = Path(col.media.dir())
    if not media_dir.is_dir():
        return {"deck": deck or "all decks", "notes_inspected": len(note_ids), "media_files": 0, "missing_references": sorted(referenced), "unused_files": [], "duplicate_content_groups": [], "large_files": []}
    files = [p for p in media_dir.iterdir() if p.is_file()]
    existing = {p.name for p in files}
    missing = sorted(referenced - existing)
    unused = sorted(existing - referenced)
    hashes: dict[str, list[str]] = {}
    large = []
    for path in files:
        try:
            size = path.stat().st_size
            if size >= large_file_bytes:
                large.append({"filename": path.name, "size_bytes": size})
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            hashes.setdefault(digest, []).append(path.name)
        except OSError:
            continue
    duplicates = [{"sha256": digest, "filenames": names} for digest, names in hashes.items() if len(names) > 1]
    return {
        "deck": deck or "all decks",
        "notes_inspected": len(note_ids),
        "notes_limit_reached": len(note_ids) >= max_notes,
        "media_files": len(files),
        "referenced_files": len(referenced),
        "missing_references": missing[:250],
        "missing_count": len(missing),
        "unused_files": unused[:250],
        "unused_count": len(unused),
        "duplicate_content_groups": duplicates[:100],
        "large_files": sorted(large, key=lambda x: -x["size_bytes"])[:100],
        "warning": "Unused-file results are scoped to the selected deck when deck is provided; a file may be used by notes outside that deck.",
    }


@Tool(
    "transform_media_image",
    "Create a transformed copy of an existing image in Anki media. Supports foreground recolouring "
    "(white/black), background preservation or removal, and maximum-dimension resizing. Requires Pillow. "
    "The source file is never overwritten.",
    title="Transform Media Image",
    write=True,
    destructive_hint=False,
)
def transform_media_image(
    filename: Annotated[str, Field(description="Existing image filename in collection.media")],
    output_filename: Annotated[str, Field(description="New image filename; use a distinct filename")],
    foreground: Annotated[Literal["white", "black"], Field(description="Colour applied to the detected image content")] = "white",
    background: Annotated[Literal["preserve", "transparent", "white", "black"], Field(description="How to render the estimated background")] = "preserve",
    max_dimension: Annotated[int, Field(description="Maximum width or height in pixels (1-8192)")] = 4096,
    threshold: Annotated[int, Field(description="Contrast threshold for separating foreground from the corner-colour background (1-255)")] = 12,
) -> dict[str, Any]:
    if not 1 <= max_dimension <= 8192 or not 1 <= threshold <= 255:
        raise HandlerError("max_dimension must be 1-8192 and threshold 1-255", code="validation_error")
    filename = sanitize_media_filename(filename)
    output_filename = sanitize_media_filename(output_filename)
    if filename == output_filename:
        raise HandlerError("output_filename must differ from filename; source files are never overwritten", code="validation_error")
    validate_media_filename_type(filename, allowed_types=["image/webp"])
    validate_media_filename_type(output_filename, allowed_types=["image/png", "image/jpeg", "image/webp"])
    col = get_col()
    source = Path(col.media.dir()) / filename
    if not source.is_file():
        raise HandlerError(f"Source image not found: {filename}", code="not_found")
    try:
        from PIL import Image, ImageChops, ImageStat
    except ImportError:
        raise HandlerError("Pillow is not installed in this Anki runtime", hint="Install Pillow into the Anki add-on runtime before using image transformation.", code="dependency_missing")
    try:
        image = Image.open(source).convert("RGB")
        original_size = image.size
        width, height = image.size
        if max(width, height) > max_dimension:
            scale = max_dimension / max(width, height)
            image = image.resize((max(1, round(width * scale)), max(1, round(height * scale))), getattr(Image, 'Resampling', Image).LANCZOS)
        w, h = image.size
        px = image.load()
        corner_samples = [px[0, 0], px[w - 1, 0], px[0, h - 1], px[w - 1, h - 1]]
        bg = tuple(round(sum(sample[channel] for sample in corner_samples) / len(corner_samples)) for channel in range(3))
        background_layer = Image.new("RGB", image.size, bg)
        difference = ImageChops.difference(image, background_layer).convert("L")
        mask = difference.point(lambda value: 255 if value >= threshold else 0)
        fg = (255, 255, 255) if foreground == "white" else (0, 0, 0)
        fg_layer = Image.new("RGB", image.size, fg)
        if background == "preserve":
            result = Image.composite(fg_layer, image, mask)
        elif background == "transparent":
            result = fg_layer.convert("RGBA")
            result.putalpha(mask)
        else:
            bg_color = (255, 255, 255) if background == "white" else (0, 0, 0)
            result = Image.composite(fg_layer, Image.new("RGB", image.size, bg_color), mask)
        output = BytesIO()
        suffix = Path(output_filename).suffix.lower()
        fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".png": "PNG"}.get(suffix)
        if fmt is None:
            raise HandlerError("output_filename must end in .png, .jpg, .jpeg or .webp", code="validation_error")
        if background == "transparent" and fmt == "JPEG":
            raise HandlerError("Transparent backgrounds require PNG or WEBP output", code="validation_error")
        if fmt == "JPEG" and result.mode == "RGBA":
            flattened = Image.new("RGB", result.size, (0, 0, 0))
            flattened.paste(result, mask=result.getchannel("A"))
            result = flattened
        save_kwargs = {"quality": 90, "optimize": True} if fmt in ("JPEG", "WEBP") else {"optimize": True}
        result.save(output, format=fmt, **save_kwargs)
        data = output.getvalue()
        actual_filename = col.media.write_data(output_filename, data)
    except HandlerError:
        raise
    except Exception as exc:
        raise HandlerError(f"Image transformation failed: {exc}", hint="Check that the source file is a supported image and try a different contrast threshold.")
    return {
        "source_filename": filename,
        "output_filename": actual_filename,
        "original_dimensions": list(original_size),
        "output_dimensions": list(result.size),
        "foreground": foreground,
        "background": background,
        "threshold": threshold,
        "bytes_written": len(data),
        "source_retained": True,
        "message": "A transformed copy was added to collection.media; update a note with replace_note_media to use it.",
    }
