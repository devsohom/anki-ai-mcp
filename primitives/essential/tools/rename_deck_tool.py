"""Rename deck tool - rename an existing Anki deck and its subdecks."""
from typing import Annotated, Any

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col

DEFAULT_DECK_ID = 1


@Tool(
    "rename_deck",
    "Rename an existing deck. Pass the current full name as deck_name and the new full name as new_name, "
    "using '::' for nesting (e.g., 'Old::Child' -> 'New::Child'). Renaming a parent deck also renames "
    "all of its subdecks. Fails if the deck does not exist, if new_name is already used by another deck, "
    "or for the Default deck. Returns deckId, oldName and newName.",
    title="Rename Deck",
    write=True,
    idempotent_hint=True,
)
def rename_deck(
    deck_name: Annotated[
        str, Field(description="Current full deck name, including any 'Parent::Child' path")
    ],
    new_name: Annotated[
        str, Field(description="New full deck name, including any 'Parent::Child' path")
    ],
) -> dict[str, Any]:
    col = get_col()

    old = deck_name.strip()
    new = new_name.strip()
    if not old:
        raise HandlerError("Deck name must not be empty", code="validation_error")
    if not new:
        raise HandlerError("New deck name must not be empty", code="validation_error")
    if any(part.strip() == "" for part in new.split("::")):
        raise HandlerError("New deck name parts cannot be empty", code="validation_error")

    # by_name() is a lookup only; decks.id() would create the deck if missing.
    deck = col.decks.by_name(old)
    if deck is None:
        raise HandlerError(
            f'Deck "{old}" not found',
            hint="list_decks lists the available decks",
            code="not_found",
            deck_name=old,
        )
    if deck["id"] == DEFAULT_DECK_ID:
        raise HandlerError("The Default deck cannot be renamed", code="validation_error")

    existing_id = col.decks.id_for_name(new)
    if existing_id is not None and existing_id != deck["id"]:
        raise HandlerError(
            f'A deck named "{new}" already exists',
            hint="Choose a different name, or delete the existing deck first",
            code="validation_error",
            deck_name=new,
        )

    old_name = deck["name"]
    col.decks.rename(deck, new)

    renamed = col.decks.name_if_exists(deck["id"]) or new
    return {
        "deckId": deck["id"],
        "oldName": old_name,
        "newName": renamed,
        "message": f'Renamed deck "{old_name}" to "{renamed}"',
    }
