"""Create deck tool - create a new Anki deck."""
from typing import Annotated, Any

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col


@Tool(
    "create_deck",
    'Create a new empty Anki deck. Supports nested parent::child structure of any depth '
    '(e.g., "Japanese::Tokyo" creates parent deck "Japanese" and child deck "Tokyo"; '
    '"Medicine::Year 1::Anatomy" creates all three levels). Missing parent decks are created automatically. '
    'Will not overwrite existing decks. '
    'Creates the deck only; it adds no notes or cards. '
    'Returns deckId and created flag (false if deck already existed).',
    title="Create Deck",
    write=True,
    destructive_hint=False,
    idempotent_hint=True,
)
def create_deck(
    deck_name: Annotated[
        str, Field(description='Deck name, optionally nested with "::" (e.g., "Parent::Child::Grandchild")')
    ],
) -> dict[str, Any]:
    col = get_col()

    parts = deck_name.split("::")

    if any(part.strip() == "" for part in parts):
        raise HandlerError("Deck name parts cannot be empty")

    # id_for_name() matches case-insensitively, the same lookup decks.id() uses
    # to reuse an existing deck.
    deck_exists = col.decks.id_for_name(deck_name) is not None
    parent_name = "::".join(parts[:-1])
    parent_exists = len(parts) > 1 and col.decks.id_for_name(parent_name) is not None

    deck_id = col.decks.id(deck_name)
    # The stored name keeps the spelling of whichever deck (or ancestor) existed
    # first, which can differ in case from the input.
    stored_name = col.decks.name_if_exists(deck_id) or deck_name

    response: dict[str, Any] = {
        "deckId": deck_id,
        "deckName": stored_name,
        "created": not deck_exists,
    }

    if deck_exists:
        response["exists"] = True
        response["message"] = f'Deck "{stored_name}" already exists'
    else:
        stored_parts = stored_name.split("::")
        if len(stored_parts) > 1:
            parent = "::".join(stored_parts[:-1])
            child = stored_parts[-1]
            response["parentDeck"] = parent
            response["childDeck"] = child
            if parent_exists:
                response["message"] = (
                    f'Successfully created child deck "{child}" '
                    f'under existing parent deck "{parent}"'
                )
            else:
                response["message"] = (
                    f'Successfully created deck "{stored_name}" '
                    f'(missing parent decks were created as needed)'
                )
        else:
            response["message"] = f'Successfully created deck "{stored_name}"'

    return response
