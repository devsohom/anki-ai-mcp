# AnkiMCP

A private **Anki Model Context Protocol (MCP) Server** that connects Anki with AI assistants, enabling controlled interaction with flashcards, decks, review scheduling, media and collection data.

### Core features

- **MCP server and Anki integration:** Work with notes, cards, decks, models, templates, tags and the native reviewer.
- **Card and deck management:** Create, search, edit, move, flag, suspend, reschedule and organise cards.
- **Filtered decks:** Create, inspect, rebuild, empty and remove filtered study sessions.
- **FSRS tools:** Inspect and optimise scheduler parameters and inspect card memory state.
- **Media management:** List, read, audit, transform, import and replace note media. Image transformation is optional and requires Pillow in the Anki runtime.
- **Revision intelligence:** Deck health checks, review analytics, weak-card detection, review forecasts and revision workload planning.
- **Exam preparation:** Generate question-only practice sessions, then retrieve a separate rendered answer key.
- **Content quality:** Find exact duplicate prompts, search for similar wording, audit blank/long fields and compare notes against user-supplied specification points.
- **Automation helpers:** Preview/apply keyword-based tagging, perform exact bulk field replacements and create smart filtered decks.
- **Version history and backups:** Save per-note snapshots and export/restore portable note-level JSON backups in the active Anki profile.
- **Transport and security:** HTTP and tunnel transports, request authentication, URL/path validation and configurable tool visibility.
- **Bundled dependencies:** Required MCP runtime dependencies are packaged with the add-on.

### Intelligence and safety notes

- Similarity and specification-coverage results use local lexical heuristics. They are candidate-finding aids, not semantic proof that content is equivalent or fully covered.
- Exam-readiness output is a transparent prioritisation indicator, not a validated grade prediction.
- Bulk reformatting, tagging and restore operations support preview-first workflows.
- Media replacement retains the old file; it does not delete the original asset.
- Note version snapshots are stored under the active Anki profile's `ankimcp_data/note_history` directory.
- JSON note backups are stored under `ankimcp_data/backups`. They contain note fields, tags, model and deck names only; they do **not** include media bytes, review history, scheduling or collection settings. Backup restore creates new notes and does not overwrite existing notes.

### Compatibility

- **Package:** `anki_mcp_server`
- **Anki Versions:** 25.02 – 25.09.2
- **Python:** 3.10+

### Development checks

Pull requests run Python syntax compilation and a static check that MCP tool names are unique and the new tool modules are discoverable.
