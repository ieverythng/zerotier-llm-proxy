# Single-peer Watson relay over ZeroTier

The relay exposes `GET /v1/models` and `POST /v1/chat/completions` on port `44141`. Chat accepts only `inkling2-mini-long`. The upstream must already be listening on `127.0.0.1:4141` in the relay's network namespace. The relay has no credential of its own: it forwards the client's inference bearer to that upstream. Successful responses, including SSE, are streamed unchanged. HTTP 409 means the upstream is busy; the relay does not retry.

## Configure both ends

Set both variables on the relay **and** in the approved client's environment. Example values below are reserved for documentation; substitute the actual pair privately.

| Variable | Example | Meaning |
| --- | --- | --- |
| `WATSON_RELAY_HOST_IPV4` | `192.0.2.10` | IPv4 address assigned to the relay's ZeroTier interface |
| `WATSON_RELAY_PEER_IPV4` | `192.0.2.20` | Exact IPv4 source address of the one approved client |

There are no defaults. Do not supply a DNS name, subnet, list, wildcard or loopback address. The addresses must differ. The relay requires a local, non-internal IPv4 interface whose name contains `ZeroTier` (case-insensitive); it refuses to bind if that address is absent or ambiguous. It does not fall back to another interface. Use a trusted, access-controlled ZeroTier network: this hop uses HTTP, not TLS, and the bearer must not transit an untrusted network.

## Run and verify

On the relay host, run `node scripts/watson-barcelona-relay.cjs` with those variables set. On the approved client, in the same network namespace as the intended caller, run `python scripts/verify-watson-barcelona.py`. The probe binds its socket to the configured peer address and connects directly to the configured relay. Check the addresses through a trusted channel first; a `401` is not proof of server identity.

The probe first expects HTTP 401 **without** a token. Only then does it read `WATSON_INFERENCE_TOKEN` from its environment or prompt privately on a terminal. Do not put a bearer on the command line or in the repository. It checks the authenticated model list, then sends one short chat. A 403 indicates that the relay rejected the source or request; fix the address/route rather than opening the listener. The probe never retries.

For an offline check, `node --test tests/watson-barcelona-relay.test.cjs` uses mock interface data and temporary loopback fixtures, not a deployed relay.
