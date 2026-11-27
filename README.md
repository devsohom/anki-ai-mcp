# AnkiMCP

Private source repository for the Anki MCP Server / Anki add-on.

## Contents

The original add-on package is stored under `124672614/`, preserving its internal directory structure. It includes the MCP server, Anki integration primitives, transport/tunnel components, and bundled runtime dependencies.

## Security

User-specific credentials and private-key material from the supplied archive were intentionally excluded. Configure secrets locally rather than committing them to source control.

## Compatibility

The add-on manifest identifies the package as `anki_mcp_server` and declares Anki version compatibility from 25.02 through 25.09.2.
