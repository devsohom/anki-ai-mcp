AnkiMCP hosted relay configuration

This add-on can connect to an optional hosted or self-hosted relay.

To use a relay, configure its WebSocket endpoint in the add-on settings. The endpoint should use secure WebSockets (wss://) and must implement the AnkiMCP device relay protocol.

No relay hostname, account name, invitation code, API key, OAuth token or user-specific endpoint is included in this repository. Configure these values locally and keep credentials out of source control.

For self-hosting, deploy the relay service separately and enter its endpoint in the AnkiMCP settings.
