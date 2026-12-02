"""Persistent note snapshots and portable note-backup tools.

Snapshots and JSON exports are stored inside the active Anki profile, outside the
Git repository. Restore operations are preview-first and create new notes unless
an explicit snapshot restore targets an existing note.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
import json
import re
import uuid

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col, get_mw


_MAX_NOTES = 100
_MAX_HISTORY_PER_NOTE = 30
_MAX_BACKUP_BYTES = 25 * 1024 * 1024


def _data_root() -> Path:
    mw = get_mw()
    profile_folder = Path(mw.pm.profileFolder()).resolve()
    root = profile_folder / "ankimcp_data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _history_path(note_id: int) -> Path:
    return _data_root() / "note_history" / f"{note_id}.json"


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HandlerError(f"Could not read AnkiMCP data file: {exc}", path=str(path))


def _atomic_json_write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise HandlerError(f"Could not save AnkiMCP data: {exc}", path=str(path))


def _valid_backup_name(name: str) -> str:
    if not name or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
        raise HandlerError(
            "backup_name must be 1-80 characters using letters, numbers, dot, dash or underscore",
            code="validation_error",
        )
    return name


@Tool(
    "snapshot_note_versions",
    "Save a version snapshot of one or more notes in the active Anki profile, including their "
    "model, fields and tags. Keeps the latest 30 snapshots per note for rollback.",
    title="Snapshot Note Versions",
    write=True,
    destructive_hint=False,
)
def snapshot_note_versions(
    note_ids: Annotated[list[int], Field(description="Note IDs to snapshot (1-100)")],
    label: Annotated[str, Field(description="Short reason or label for this snapshot")] = "manual snapshot",
) -> dict[str, Any]:
    if not note_ids or len(note_ids) > _MAX_NOTES:
        raise HandlerError("Provide between 1 and 100 note IDs", code="validation_error")
    col = get_col()
    saved = []
    missing = []
    for note_id in dict.fromkeys(note_ids):
        try:
            note = col.get_note(note_id)
        except Exception:
            missing.append(note_id)
            continue
        path = _history_path(note_id)
        history = _read_json(path, [])
        if not isinstance(history, list):
            raise HandlerError(f"History file for note {note_id} has an invalid format", path=str(path))
        snapshot = {
            "snapshot_id": uuid.uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "label": label[:160],
            "note_id": note_id,
            "model_name": note.note_type()["name"],
            "fields": {name: value for name, value in note.items()},
            "tags": list(note.tags),
        }
        history.append(snapshot)
        history = history[-_MAX_HISTORY_PER_NOTE:]
        _atomic_json_write(path, history)
        saved.append({"note_id": note_id, "snapshot_id": snapshot["snapshot_id"]})
    return {
        "snapshots_saved": len(saved),
        "snapshots": saved,
        "not_found": missing,
        "retention_per_note": _MAX_HISTORY_PER_NOTE,
        "storage": "active Anki profile / ankimcp_data / note_history",
    }


@Tool(
    "get_note_version_history",
    "List saved snapshots for a note, newest first. Returns snapshot IDs, dates, labels and "
    "field names so a specific version can be inspected or restored.",
    title="Note Version History",
)
def get_note_version_history(
    note_id: Annotated[int, Field(description="Note ID")],
    limit: Annotated[int, Field(description="Maximum snapshots to return (1-30)")] = 20,
) -> dict[str, Any]:
    if note_id <= 0 or not 1 <= limit <= _MAX_HISTORY_PER_NOTE:
        raise HandlerError("note_id must be positive and limit must be 1-30", code="validation_error")
    history = _read_json(_history_path(note_id), [])
    if not isinstance(history, list):
        raise HandlerError("Note history file has an invalid format")
    items = []
    for item in reversed(history[-limit:]):
        fields = item.get("fields", {})
        items.append({
            "snapshot_id": item.get("snapshot_id"),
            "created_at": item.get("created_at"),
            "label": item.get("label"),
            "model_name": item.get("model_name"),
            "field_names": list(fields.keys()) if isinstance(fields, dict) else [],
            "field_previews": {key: str(value)[:180] for key, value in fields.items()} if isinstance(fields, dict) else {},
            "tags": item.get("tags", []),
        })
    return {"note_id": note_id, "snapshot_count_returned": len(items), "history": items}


@Tool(
    "restore_note_version",
    "Restore an existing note from a saved snapshot. Preview-first: dry_run defaults True. "
    "Requires confirm_restore=True to write and refuses snapshots from a different note type.",
    title="Restore Note Version",
    write=True,
)
def restore_note_version(
    note_id: Annotated[int, Field(description="Existing note ID to restore")],
    snapshot_id: Annotated[str, Field(description="Snapshot ID returned by get_note_version_history")],
    dry_run: Annotated[bool, Field(description="Preview without writing; default True")] = True,
    confirm_restore: Annotated[bool, Field(description="Required True when dry_run=False")] = False,
) -> dict[str, Any]:
    if note_id <= 0 or not snapshot_id:
        raise HandlerError("note_id and snapshot_id are required", code="validation_error")
    history = _read_json(_history_path(note_id), [])
    snapshot = next((entry for entry in history if entry.get("snapshot_id") == snapshot_id), None)
    if snapshot is None:
        raise HandlerError("Snapshot not found for this note", code="not_found")
    col = get_col()
    try:
        note = col.get_note(note_id)
    except Exception:
        raise HandlerError(f"Note {note_id} was not found", code="not_found")
    current_model = note.note_type()["name"]
    if snapshot.get("model_name") != current_model:
        raise HandlerError(
            "Snapshot model does not match the current note type",
            hint="Restore is restricted to the same note type to avoid corrupting fields.",
            snapshot_model=snapshot.get("model_name"),
            current_model=current_model,
        )
    saved_fields = snapshot.get("fields")
    if not isinstance(saved_fields, dict) or set(saved_fields) != set(note.keys()):
        raise HandlerError("Snapshot fields do not match the current note schema; restore was not applied.")
    if not dry_run and not confirm_restore:
        raise HandlerError("confirm_restore=True is required when dry_run=False", code="confirmation_required")
    if not dry_run:
        for name, value in saved_fields.items():
            note[name] = value
        note.tags = list(snapshot.get("tags", []))
        col.update_note(note)
    return {
        "note_id": note_id,
        "snapshot_id": snapshot_id,
        "dry_run": dry_run,
        "fields_to_restore": list(saved_fields.keys()),
        "tags_to_restore": snapshot.get("tags", []),
        "restored": not dry_run,
        "message": "Preview only; set dry_run=False and confirm_restore=True to apply." if dry_run else "Note restored from snapshot.",
    }


@Tool(
    "create_notes_backup",
    "Export selected Anki notes to a portable JSON backup in the active profile. Includes note "
    "fields, tags, model names and home deck names; this is a note-level backup, not a full collection backup.",
    title="Create Notes Backup",
    write=True,
    destructive_hint=False,
)
def create_notes_backup(
    note_ids: Annotated[list[int], Field(description="Note IDs to export (1-100)")],
    backup_name: Annotated[str, Field(description="Backup name without extension (letters, numbers, dot, dash, underscore)")],
) -> dict[str, Any]:
    if not note_ids or len(note_ids) > _MAX_NOTES:
        raise HandlerError("Provide between 1 and 100 note IDs", code="validation_error")
    backup_name = _valid_backup_name(backup_name)
    col = get_col()
    records = []
    missing = []
    for note_id in dict.fromkeys(note_ids):
        try:
            note = col.get_note(note_id)
        except Exception:
            missing.append(note_id)
            continue
        cards = col.find_cards(f"nid:{note_id}")
        deck_name = ""
        if cards:
            try:
                deck_name = col.decks.name_if_exists(col.get_card(cards[0]).current_deck_id()) or ""
            except Exception:
                deck_name = ""
        records.append({
            "original_note_id": note_id,
            "model_name": note.note_type()["name"],
            "deck_name": deck_name,
            "fields": {name: value for name, value in note.items()},
            "tags": list(note.tags),
        })
    payload = {
        "format": "ankimcp-notes-backup-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "notes": records,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(encoded.encode("utf-8")) > _MAX_BACKUP_BYTES:
        raise HandlerError("Backup exceeds 25 MiB; split the note IDs into smaller batches", code="limit_exceeded")
    path = _data_root() / "backups" / f"{backup_name}.json"
    if path.exists():
        raise HandlerError(f"Backup already exists: {backup_name}", hint="Choose a different backup_name; existing backups are never overwritten.")
    _atomic_json_write(path, payload)
    return {
        "backup_name": backup_name,
        "path": str(path),
        "notes_exported": len(records),
        "not_found": missing,
        "size_bytes": path.stat().st_size,
        "format": payload["format"],
        "warning": "This is a note-level backup. It does not include review history, scheduling, media bytes or collection settings.",
    }


@Tool(
    "list_notes_backups",
    "List JSON note backups stored in the active Anki profile.",
    title="List Notes Backups",
)
def list_notes_backups() -> dict[str, Any]:
    folder = _data_root() / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for path in sorted(folder.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            stat = path.stat()
            data = _read_json(path, {})
            files.append({
                "backup_name": path.stem,
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                "note_count": len(data.get("notes", [])) if isinstance(data, dict) else None,
                "format": data.get("format") if isinstance(data, dict) else None,
            })
        except OSError:
            continue
    return {"backup_count": len(files), "backups": files, "storage": str(folder)}


@Tool(
    "restore_notes_backup",
    "Restore a note-level JSON backup by creating new notes; existing notes are never overwritten. "
    "Dry-run by default. Requires confirm_restore=True to create notes, and validates note types and decks.",
    title="Restore Notes Backup",
    write=True,
)
def restore_notes_backup(
    backup_name: Annotated[str, Field(description="Backup name returned by list_notes_backups, without .json")],
    dry_run: Annotated[bool, Field(description="Preview the import without creating notes; default True")] = True,
    confirm_restore: Annotated[bool, Field(description="Required True when dry_run=False")] = False,
) -> dict[str, Any]:
    backup_name = _valid_backup_name(backup_name)
    path = _data_root() / "backups" / f"{backup_name}.json"
    if not path.is_file():
        raise HandlerError(f"Backup not found: {backup_name}", code="not_found")
    if path.stat().st_size > _MAX_BACKUP_BYTES:
        raise HandlerError("Backup exceeds 25 MiB", code="limit_exceeded")
    payload = _read_json(path, {})
    if not isinstance(payload, dict) or payload.get("format") != "ankimcp-notes-backup-v1" or not isinstance(payload.get("notes"), list):
        raise HandlerError("Unsupported or malformed notes backup")
    col = get_col()
    ready = []
    skipped = []
    for index, record in enumerate(payload["notes"]):
        if not isinstance(record, dict) or not isinstance(record.get("fields"), dict):
            skipped.append({"index": index, "reason": "invalid_record"})
            continue
        model = col.models.by_name(record.get("model_name", ""))
        if model is None:
            skipped.append({"index": index, "reason": "model_not_found", "model_name": record.get("model_name")})
            continue
        deck_name = record.get("deck_name") or "Default"
        deck = col.decks.by_name(deck_name)
        if deck is None:
            skipped.append({"index": index, "reason": "deck_not_found", "deck_name": deck_name})
            continue
        field_names = {field["name"] for field in model["flds"]}
        if set(record["fields"]) != field_names:
            skipped.append({"index": index, "reason": "field_schema_mismatch"})
            continue
        ready.append((record, model, deck))
    if not dry_run and not confirm_restore:
        raise HandlerError("confirm_restore=True is required when dry_run=False", code="confirmation_required")
    created_ids = []
    if not dry_run:
        for record, model, deck in ready:
            from anki.notes import Note\n            note = Note(col, model)
            for field_name, value in record["fields"].items():
                note[field_name] = value
            note.tags = list(record.get("tags", []))
            col.add_note(note, deck["id"])
            created_ids.append(note.id)
    return {
        "backup_name": backup_name,
        "dry_run": dry_run,
        "valid_notes": len(ready),
        "skipped": skipped,
        "created_count": len(created_ids),
        "created_note_ids": created_ids,
        "message": "Preview only; set dry_run=False and confirm_restore=True to create new notes." if dry_run else "Backup notes restored as new notes. Existing notes were not modified.",
    }
