AnkiMCP Hosted Relay — Configuration Guide
===========================================

This document describes how to configure AnkiMCP with a self-hosted relay.
No relay hostname, account, invitation code, or user credentials are bundled
with AnkiMCP.

FIRST-TIME SETUP
----------------
1. Install the AnkiMCP add-on ZIP in Anki (Tools > Add-ons > Install from file).
2. Restart Anki and open Tools > AnkiMCP Server Settings.
3. Configure the WebSocket relay URL supplied by your relay administrator.
4. If the relay requires an account name, enter the username supplied by the
   administrator. Leave it blank if the relay does not use usernames.
5. Complete the relay's device registration and OAuth authorisation flow.

SECURITY
--------
- Relay URLs and usernames are configuration, not credentials.
- Device credentials are generated separately for each installation and are
  stored locally in Anki's user_files directory.
- Never commit device credentials, OAuth tokens, invitation codes, or API keys.
- Keep private relay configuration out of shared source code.

NOTES
-----
- Keep Anki running while using a remote MCP connection.
- Relay capacity and device limits depend on the relay implementation.
