AnkiMCP Hosted Relay — production hostname build 0.42.1
======================================================

Relay WebSocket: wss://anki.sohom.co.uk/__device/ws
Personal MCP endpoint: https://anki.sohom.co.uk/mcp/<username>

FIRST-TIME SETUP
----------------
1. Install this add-on ZIP in Anki (Tools > Add-ons > Install from file).
2. Restart Anki and open Tools > AnkiMCP Server Settings.
3. In Cloud Tunnel, paste a single-use invitation code supplied by the administrator.
4. Select Register. The add-on creates a private device credential and connects in the background.
5. Copy the personal MCP URL and AI connection code shown in the panel.
6. Add the MCP URL to your AI client and complete its OAuth authorisation.

EXISTING BETA INSTALLATIONS
---------------------------
This build migrates the relay hostname from the staging workers.dev address to anki.sohom.co.uk automatically. Existing device credentials are preserved because both hostnames use the same relay and database.

SECURITY
--------
- Invitation codes are single-use and expire.
- Device credentials remain stored locally in Anki's user_files directory.
- MCP access is protected by OAuth; the URL is not a password.
- Read-only access is the default. Write/review scopes require explicit authorisation.
- Never share device credentials or AI connection codes with untrusted people.

NOTES
-----
- Keep Anki running while using the remote MCP connection.
- The relay supports one active Anki device connection per account in this release.
