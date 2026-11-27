"""Delete deck tool - permanently delete a deck with its subdecks and cards."""
from typing import Annotated, Any

from pydantic import Field

from ....tool_decorator import Tool
from ....handler_wrappers import HandlerError, get_col

DEFAULT_DECK_ID = 1


@Tool(
    "delete_deck",
    "Permanently delete a deck, including all of its subdecks and every card in them. "
    "This cannot be undone. Before calling with confirmDeletion=true, you must ask the user to confirm, "
    "naming the deck and the deck and card counts from a dry run. "
    "Requires confirmDeletion=true as a safeguard; the call fails without it. "
    "Use dry_run=true to preview how many decks and cards would be removed "
    "(confirmDeletion is ignored during dry runs). The Default deck cannot be deleted. "
    "Returns deletedDeckCount and cardsDeleted.",
    title="Delete Deck",
    write=True,
    idempotent_hint=True,
)
def delete_deck(
    deck_name: Annotated[
        str, Field(description="Full deck name to delete, including any 'Parent::Child' path")
    ],
    confirmDeletion: Annotated[
        bool, Field(description="Required safeguard; must be true to actually delete")
    ] = False,
    dry_run: Annotated[
        bool, Field(description="Preview the deletion without removing anything")
    ] = False,
) -> dict[str, Any]:
    col = get_col()

    name = deck_name.strip()
    if not name:
        raise HandlerError("Deck name must not be empty", code="validation_error")

    deck = col.decks.by_name(name)
    if deck is None:
        raise HandlerError(
            f'Deck "{name}" not found',
            hint="list_decks lists the available decks",
            code="not_found",
            deck_name=name,
        )
    if deck["id"] == DEFAULT_DECK_ID:
        raise HandlerError("The Default deck cannot be deleted", code="validation_error")

    full_name = deck["name"]
    prefix = full_name + "::"
    deck_ids = [
        d.id
        for d in col.decks.all_names_and_ids()
        if d.id == deck["id"] or d.name.startswith(prefix)
    ]
    card_count = sum(len(col.decks.cids(did, children=False)) for did in deck_ids)
    subdeck_count = len(deck_ids) - 1

    summary = {
        "deckId": deck["id"],
        "deckName": full_name,
        "deletedDeckCount": len(deck_ids),
        "subdeckCount": subdeck_count,
        "cardsDeleted": card_count,
    }

    if dry_run:
        return {
            **summary,
            "dry_run": True,
            "message": (
                f'Dry run: would delete deck "{full_name}"'
                f"{f' and {subdeck_count} subdeck(s)' if subdeck_count else ''}, "
                f"removing {card_count} card(s)"
            ),
            "hint": "Ask the user to confirm, then set dry_run=false and confirmDeletion=true",
        }

    if not confirmDeletion:
        raise HandlerError(
            f'Deletion not confirmed. Set confirmDeletion to true to permanently delete deck "{full_name}" '
            f"with {len(deck_ids)} deck(s) and {card_count} card(s). This action cannot be undone!",
            hint="Ask the user to confirm first, or use dry_run=true to preview the deletion",
            code="validation_error",
        )

    col.decks.remove(deck_ids)

    return {
        **summary,
        "dry_run": False,
        "message": f'Deleted deck "{full_name}" with {len(deck_ids)} deck(s) and {card_count} card(s)',
        "warning": "These decks and cards have been permanently deleted",
        "hint": "Consider syncing with AnkiWeb to propagate deletions to other devices",
    }
