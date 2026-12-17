# 002 — OpenAI-format pass-through engine

**Status:** Closed on 2026-12-17: implemented in steps 0 to 11 of `implementation-plan.md`, each merged through its own pull request, with every acceptance criterion checked. The items it leaves open are listed at the end. In progress from 2026-12-05. Approved by the General Manager on 2026-12-04. Written that day from the Think in `think.md`, whose open questions the General Manager answered with the recommended option each, and revised in review the same day.

**Package:** `openroi-llm`, at the root of this repository (`pyproject.toml`, `src/openroi_llm/`, `tests/`). The conformance suite stays in `conformance/` (ADR-010). How to configure and run it: the repository's `README.md`.

## Purpose

Spec 001 gave the project its acceptance test. This spec is the first slice of the engine: the smallest engine that passes that suite at L1 and L2 with nothing left `not_verifiable`, and that already has the shape the later specs build on.

It does three things:

1. **Pass-through to OpenAI-format providers.** The client's format is the provider's format, so the engine forwards the call and reads the usage (ADR-002). This covers OpenAI, OpenRouter and any endpoint that speaks the OpenAI wire.
2. **Isolated tenants.** Each client credential belongs to one tenant, and each tenant reaches the provider only with its own upstream credential (Constitution §1.10, §1.12).
3. **One event per call,** on every exit of the call, with the provider's usage as received and as disjoint counters. The suite reads it through observation schema v1 (spec 001).

## Concepts

- **Client model.** The name a client sends in `model`. Each one is a `model_name` of the configuration.
- **Deployment.** What a client model is sent to: a provider prefix, an upstream model name, a base URL and a timeout. In this spec each client model has exactly one deployment.
- **Tenant.** An isolated identity, with its own client credentials and its own upstream credentials. The engine keeps no state that two tenants share on the call path.
- **Step.** A point of the call where the engine hands control to code the operator can replace. This spec defines two: `authenticate` and `credentials`.
- **Call.** One client request on a supported route, from the moment it is received until its response ends, whatever the reason it ends. Each call of an authenticated tenant produces exactly one event.

## Contracts

All seven contracts carry a version number (Constitution §2, versioned contracts). An incompatible change bumps the major version and requires an ADR.

### Client API, version 1

| Route | What it does |
|---|---|
| `POST /v1/chat/completions` | Plain or streaming (`"stream": true`), forwarded to the deployment |
| `POST /v1/embeddings` | Forwarded to the deployment |
| `GET /v1/models` | The configured client models, from the configuration: `{"object": "list", "data": [{"id", "object": "model", "created": 0, "owned_by": "openroi-llm"}]}`. Never calls a provider |

Every route needs a client credential, sent as `Authorization: Bearer <credential>`. Any other path answers 404 `route_not_found`; a known path with another method answers 405 `method_not_allowed`.

**Order of checks.** Route, method, client credential (`authenticate`), then the body: size and JSON, refused fields, `model`, the deployment, and last the `credentials` step. A client that is not authenticated learns nothing about the body it sent or the models that are configured.

**The request.** The body must be a JSON object of at most `limits.max_body_bytes` bytes, with `model` a string. The engine reads only `model`, `stream` and `stream_options`, and looks for the refused fields; it does not validate the rest, which the provider judges.

**Refused fields.** A body with any of these top-level fields is answered 400 `credential_in_body` before anything is sent upstream, whatever its value: `api_key`, `api_base`, `base_url`, `api_version`, `organization`, `extra_headers`, `headers`, `custom_llm_provider`. The list is part of this contract; adding a field is a compatible change, removing one is not.

**Request headers.** The engine reads `authorization` and `x-request-id`. It forwards no client header upstream except `accept`.

**Response headers.** The engine sends `x-openroi-llm-call-id` with the call id on every answer. It echoes `x-request-id` when the client sent one of at most 128 visible ASCII characters. From the provider it relays only `content-type`, on an answer with a status from 200 to 299, and `retry-after` on a 429 or a 503. The `content-type` of an error is the engine's own. It never relays `set-cookie`.
Beyond these, an answer carries only HTTP's own headers, set by the ASGI server: `content-length` or `transfer-encoding: chunked`, `connection` when the connection closes, and `date`, which RFC 9110 (section 6.6.1) asks of a server with a clock. The ASGI server's `server` header is off. A test reads the headers on the wire.

### Error table, version 1

Every error the engine answers has the body:

```json
{"error": {"message": "...", "type": "...", "code": "...", "retryable": false}}
```

`code` is one of the words below; `type` is a string; `message` never holds a credential, a configuration value or a header value. An error from the provider also carries `upstream_code` and `upstream_type` when the provider's error has a `code` or a `type` that is a whole number or a short word: at most 64 letters, digits, `_`, `.` or `-`. A whole number is a JSON integer, not a boolean or a number with a fraction, of at most 9 digits with an optional minus sign. Each of the two is in the `error` object only when the provider's value is kept; any other value is dropped, not shown.

`type` is one of five words: `authentication_error` for `unauthenticated`; `not_found_error` for `route_not_found` and `model_not_found`; `invalid_request_error` for `method_not_allowed`, `invalid_request` and `credential_in_body`; `server_error` for `step_failed` and `internal_error`; `upstream_error` for the five codes that start with `upstream_`. `message` is the engine's fixed text for the code, and for `upstream_error` it names the provider's status; the text is not part of the contract, and a client reads `code`.

| Code | Status | When | Retryable |
|---|---|---|---|
| `unauthenticated` | 401 | No client credential, or one no tenant has | No |
| `route_not_found` | 404 | A path the engine does not serve | No |
| `method_not_allowed` | 405 | A served path with another method | No |
| `model_not_found` | 404 | The client model is not configured | No |
| `invalid_request` | 400 | Body not JSON, not an object, too large, `model` missing or not a string, `stream_options` not an object | No |
| `credential_in_body` | 400 | A refused field in the body | No |
| `step_failed` | 503 | A step raised, broke its contract or ran over its budget (fail closed) | Yes |
| `internal_error` | 500 | A defect of the engine itself: an error it did not expect. Logged with the error's class name only | No |
| `upstream_error` | The provider's own; 502 for a status from 300 to 399 | The provider answered with a status from 300 to 599. `message` is a fixed text of the engine that names the status, and `type` is `upstream_error` | For 408, 429 and 500 to 599, and for the 502 |
| `upstream_timeout` | 504 | No status and headers from the provider within the deployment's timeout | Yes |
| `upstream_unreachable` | 502 | The connection failed before any answer: refused, reset, name or TLS error | Yes |
| `upstream_invalid_response` | 502 | The provider answered, but not in a way the engine can relay: a status outside 100 to 599, an answer compressed although the engine asked for none, or a body that is not streamed and breaks after the headers. An answer with a status from 300 to 599 is `upstream_error` even then | Yes |
| `upstream_stream_error` | none: an error event | The provider's stream broke, went silent for longer than the timeout, or carried an error event of the provider, after the client's 200 was sent | Yes |

`internal_error` and `upstream_invalid_response` were added on 2026-12-12, approved by the General Manager. Adding a code is a compatible change: the table stays version 1.

A provider status from 400 to 599 passes through unchanged. The provider's own message is never passed on, to the client or anywhere else: a provider's error message can quote the prompt (Constitution §1.8). The client learns the status, `upstream_code` and `upstream_type`.

**An error inside a stream** is one server-sent event, `data: {"error": {...}}` with the body above, followed by the end of the response. The engine never sends `[DONE]` after an error.

### Pass-through, version 1

**To the provider.** `POST <api_base>/chat/completions` or `<api_base>/embeddings`, with:
- the client's body, with `model` replaced by the deployment's upstream model and, on a streaming call, `stream_options.include_usage` set to `true` (`stream_options` is created when absent). Every other field, `seed` included, is sent with the value received: the body goes out as equivalent JSON, not necessarily the same bytes;
- the headers `authorization: Bearer <upstream credential>`, `content-type: application/json`, `accept-encoding: identity`, `user-agent: openroi-llm/<version>`, and the client's `accept` if it sent one. The engine asks for no compression, so that what it relays is what the provider sent.

The destination is always the deployment's `api_base`. Nothing in the request can change it, and neither can the provider: the engine never follows a redirect. A provider answer with a status from 300 to 399 is answered 502 `upstream_error`.

**To the client, not streaming.** A provider answer with a status from 200 to 299 is relayed with its status and its body as received, byte for byte; the engine reads the usage from a parsed copy. A status from 400 to 599 is answered with the provider's status and the `upstream_error` body of the error table, not with the provider's body.

**To the client, streaming.** The engine waits for the provider's status and headers. A status from 400 to 599 is answered as an error of the table, as a plain JSON response. On 200 with `text/event-stream`, the engine answers 200 and relays each server-sent event as it arrives, byte for byte, comments included, flushing each one, with three exceptions:

1. When the client did not set `stream_options.include_usage` to `true`, an event whose JSON has an empty `choices` list and a `usage` object is not sent to the client. The engine still reads it.
2. When the stream breaks or goes silent (see timeouts), the engine sends the error event of the table and ends the response.
3. An event whose JSON is an object with an `error` member and no `choices` is not relayed, since it carries the provider's message: the engine sends the error event of the table in its place, with `upstream_code` and `upstream_type` when the provider's error has them, and ends the response.

Any other answer with a status from 200 to 299 is relayed as a plain response.

**Events.** The engine splits the provider's stream into events at blank lines, a line ending with CRLF, LF or CR as the server-sent events format allows, and relays each event as the exact bytes received. One event is at most 1 MiB, its terminator included; a larger one is handled as a stream that broke. Each event is read as the server-sent events format reads it, without changing the bytes relayed: comment lines and the `id` and `retry` fields are left aside, the values of its `data` lines are joined with a line feed, a byte order mark at its start is left aside, and bytes that are not UTF-8 are read as replacement characters. Its data is then `[DONE]`, a JSON object, or anything else; an event with no data or whose data is not a JSON object is relayed unchanged and its usage is not counted. Exceptions 1 and 3 apply to an event however its data is split over lines and whatever other fields it has. An event whose `event` field is `error` is a provider's error event (exception 3) whatever its data, since it names itself one. Of a provider's error event the engine reads only the error's `code` and `type`.

**End of a stream.** A stream the provider closes without `data: [DONE]` is relayed as it came, with nothing added, bytes after the last complete event included, and the call is recorded with outcome `upstream_stream_error`. A provider's error event (exception 3) gives the same outcome. A provider that never sends `[DONE]` has every stream recorded that way; this is a known limit.

**Timeouts.** Each deployment has `timeout` seconds. It bounds the wait for the provider's status and headers, and then each wait for the next bytes of the body, streaming or not. A body that stops arriving on a call that is not streaming is answered 504 `upstream_timeout`. A provider that keeps sending comments keeps the stream alive; this is a known limit.

**Client disconnect.** When the client goes away before its response has ended, the engine stops, closes the upstream connection at once, and records the call with outcome `client_disconnect`. The usage is whatever had arrived by then, usually none.

**Retries.** None. Each call sends at most one request upstream. Retries, fallbacks and health come with the router spec.

**How the engine talks to the provider,** where the contract above leaves a choice; each is the stricter reading:

- The URL is `api_base` followed by `/chat/completions` or `/embeddings`: a path in `api_base` (`/api/v1`) is kept.
- The body keeps the client's members in their order, `model` replaced in its place. `stream_options`, when created, comes last; when present, its other members are kept. `include_usage` is forced only on a streaming call of `/v1/chat/completions`: an embeddings body is sent with only its model replaced (see the edge cases). The body is compact JSON in UTF-8, non-ASCII text written as it is, not escaped. The client's object is never changed.
- On the wire the request carries exactly the five headers above, the client's `accept` only when it sent one (at most 1024 printable ASCII characters), and what HTTP/1.1 needs: `host`, `connection: keep-alive` and `content-length`. `httpx` adds `accept: */*`, `accept-encoding: gzip, deflate`, `user-agent: python-httpx/<version>` and `connection: keep-alive` by default (checked on the wire with `httpx` 0.29.0): the engine replaces the second and the third, and removes the first when the client sent no `accept`.
- One HTTP client per tenant and upstream origin (scheme, host and port), created on first use, kept while the process lives and closed at stop: there are at most tenants times configured origins. Each has its own connection pool of `http.max_connections` connections, all of which may be kept alive (for 5 seconds, `httpx`'s default).
- A client reads nothing from the environment: no `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `.netrc`, `SSL_CERT_FILE` or `SSL_CERT_DIR`. Its only proxy is `http.proxy`, whose user and password, when its URL has them, go to the proxy only. It never follows a redirect: a 3xx answer is handed to the call as it came. Its cookie jar stores no cookie and adds none to a request. It speaks HTTP/1.1 only and retries nothing.
- TLS is verified, the host name included, against the certificates of `certifi`, as `httpx` does by default. A private certificate authority cannot be added in this spec.
- `timeout` is one deadline for everything before the provider's status and headers: the wait for a free connection of the tenant's pool, the connection, TLS, sending the body and the wait for the answer. A call that cannot get a connection within it ends with `upstream_timeout` rather than waiting longer. `httpx`'s own connect, write, read and pool timeouts are set to the same number. After the headers, each read of the body is bounded by it.
- The call is handed the status, the provider's `content-type` and `retry-after`, no other header, and the body as the raw bytes received, each part as it arrives. The connection is given back, or dropped if the body was not read to its end, when the body ends, fails, is closed early or its reader is cancelled.
- An answer with a `content-encoding` other than `identity`, sent although the engine asked for none, is closed unread: the engine cannot relay what it cannot promise is the provider's text. With a status from 300 to 599 it is that status's `upstream_error`, without `upstream_code`, `upstream_type` or `retry-after`, which were not read; with any other status it is `upstream_invalid_response`.
- A failure before the headers is `upstream_timeout`, or `upstream_unreachable` for a connection refused, reset, a name or TLS error, a proxy failure or a broken answer. After the headers, the body either stops arriving for longer than `timeout` or breaks (a reset, a connection closed before the announced length, a framing error); the call maps each as the contract says. A failure carries a fixed reason word, never the text of an `httpx` error, which can quote a URL. The adapter logs nothing.
- `providers/` takes the core's objects: it imports nothing from `config/`, the logging module or the sink.

**How the call is built,** where the contract above leaves a choice; each is the stricter reading:

- One async function, `handle_call(engine, request, responder)` in `core/call.py`, applies every rule of the client API. It takes the method, the path, the client's headers, a reader of the body bounded by `limits.max_body_bytes`, and an event set when the client goes away; it answers through a responder (a start with the status and headers, then parts of the body, the last one marked). The route and method checks, the call id and `x-request-id` headers and `/v1/models` all live in it, so every answer is testable without a server; the server layer only moves bytes and reports a client that left.
- The client credential is the value of the one `authorization` header, `Bearer` in any case, one or more spaces, then visible ASCII characters. A missing, repeated or malformed header is `unauthenticated` without calling `authenticate`.
- `stream`, when present, is `true` or `false`, and `stream_options`, when present, is an object: `null` or any other value is `invalid_request`. A body over the limit is `invalid_request`; it is read no further.
- `/v1/models` reads no body and lists the client models in the order of the configuration, with an event of route `models`.
- After authentication the call runs as a task of its own, watched against the client's departure. Leaving cancels it at once, which closes the upstream connection, at any point: during the body's read, before the provider's headers, during a body that is not streamed, mid-stream. A cancellation from outside (the engine stopping) is recorded as `cancelled` and goes on: it is never swallowed. One `finally` hands the event to the sink and writes the call's log line, however the call ends; a sink that fails leaves an `internal_error` line (`where: sink`) and the call's line is still written.
- A provider's error body is read up to 64 KiB for its `code` and `type`; a longer one, or one that fails while read, gives `upstream_error` without them.
- A body that is not streamed and breaks after the headers (a reset, a connection closed before the announced length) is answered 502 `upstream_invalid_response`: the provider did answer. A failure before the headers stays `upstream_unreachable`, a broken answer head included, since `httpx` does not tell it apart from a connection closed before any answer. A stream that breaks after `[DONE]` has ended: nothing is added, and the call is `ok`.
- A status outside 100 to 599 is answered 502 `upstream_invalid_response`, and the event's `upstream_status` is null, since it holds an HTTP status.
- A stream on 200 `text/event-stream` (the media type in any case, with or without parameters) is relayed with the provider's `content-type`. Any other answer from 200 to 299, a 200 without a `content-type` included, is relayed as a plain response.
- An error the engine did not expect is logged as `internal_error` (`where: call`) with its class's name only, and answered 500 `internal_error`, or with that error's event when the stream has started; the call's event records it. When even that answer cannot be sent, the event records the status the engine meant to give.
- The event's `error_code` is the error the client was answered with. When the client leaves or the engine stops before an error reached it, the event has no `error_code`; a stream's own `upstream_stream_error` is not kept on `client_disconnect` or `cancelled` either. `status` is set once the responder has taken the start of the answer, so a client that left before it has `status` null.

### Steps, version 1

The first two steps of the extension contract (P-2). Each is an object with an async method, a declared `failure_mode` and a declared `budget_seconds`. In version 1, `failure_mode` can only be `"closed"`.

| Step | Called with | Returns | Refusal | Failure (exception, wrong type, over budget) |
|---|---|---|---|---|
| `authenticate` | The client credential (a secret value) and the request's route | A `TenantContext`, or `None` to refuse | 401 `unauthenticated` | 503 `step_failed` |
| `credentials` | The `TenantContext` and the chosen deployment (client model, provider, upstream model, base URL) | An upstream credential (a secret value) | — | 503 `step_failed` |

- **`TenantContext`**: `tenant` (a name: letters, digits, `.`, `_`, `-`, at most 64 characters) and `attributes` (a read-only mapping from short strings to short strings, for the steps that later specs add). It holds no secret. "Short" means at most 16 attributes; each key follows the name rule, and each value is at most 128 characters of printable ASCII, the space included. A context that breaks a rule cannot be built.
- **Secret values** are wrapped in a type whose `repr` and `str` never show the value.
- A failure of `credentials` is recorded in the call's event with its `error_code` and the step's name. A failure of `authenticate` leaves one log line with the step's name and no event (business rule 5). The exception's text is never logged or recorded.
- A step runs on the event loop and must not block it; a step with blocking work hands it to a thread itself.

**The built-in steps** read the `tenants` section of the configuration. `authenticate` compares the SHA-256 of the client credential with those of every tenant's credentials, using a constant-time comparison. `credentials` returns the tenant's upstream credential for the client model, else the tenant's `"*"` entry; the configuration loader guarantees that one of them exists. Their budget is 1 second.

**Replacing them.** `openroi_llm.steps.authenticate` and `openroi_llm.steps.credentials` may name an importable object (`package.module:name`) that implements the step. It is loaded at start; a wrong one stops the start.

**How a step is called,** where the table above leaves a choice (each the stricter reading):

- The methods are `async def authenticate(credential, route)` and `async def credentials(tenant, deployment)`. `route` is `chat.completions`, `embeddings` or `models`, the values of the event's `route`. `deployment` holds the client model, the provider, the upstream model and the base URL, and nothing else: no secret, no timeout.
- `failure_mode` is the string `"closed"`. `budget_seconds` is a finite number greater than 0, not a boolean. Both are checked once, at start, for the built-in steps too; the budget read then is the one applied, whatever the object says later.
- The named object is used as it is: nothing is called to build it, so a reference to a class is refused. An error at start names the configuration key and the reference, and says what is wrong: the module cannot be imported, the attribute is missing, the object declares no `failure_mode` `"closed"`, no valid budget, or no async method of the step's name. It never holds the text of an exception raised by the imported code. A reference that does not have the shape `package.module:name` is not shown.
- A failure is one of four: the step raised (an exception of its own, `asyncio.CancelledError` included), returned the wrong type, returned a value its contract does not allow, or ran over its budget. A step over its budget is cancelled; one that ignores the cancellation and returns is still over its budget. For `credentials`, a value the contract does not allow is an empty credential or one that is not visible ASCII, since it would not fit a header. Each is 503 `step_failed`, and only the step's name and one of the words `raised`, `wrong_type`, `invalid_value` or `over_budget` leave the step's runner: never the exception, its text or the value returned.
- A cancellation from outside the step (the client left, the engine is stopping) is not a failure of the step: it goes on as a cancellation, as at any other point of the call, even when the step catches it and returns.
- The built-in `authenticate` compares the credential with every client credential of every tenant on each call, without stopping at a match, so the time it takes does not tell which tenant matched or where.

### Per-call event, version 1

One JSON object per call (P-3), handed to the sink when the call ends, on every exit. Metadata only: no prompt, no response, no message of the provider, no header value, no credential.

| Field | Meaning |
|---|---|
| `event_version` | The integer 1 |
| `call_id` | The engine's id for the call, also sent as `x-openroi-llm-call-id` |
| `client_request_id` | The client's `x-request-id` when echoed (see the client API), else null |
| `tenant` | The tenant's name |
| `route` | `chat.completions`, `embeddings` or `models` |
| `model` | The client model when it is a configured one, else null. A name that is not configured is the client's free text: it is never recorded or logged |
| `deployment` | `{ "provider": "openai", "upstream_model", "api_base" }`, or null when none was chosen |
| `stream` | Whether the client asked for a stream |
| `outcome` | `ok`, `error`, `client_disconnect`, `cancelled` or `upstream_stream_error` |
| `status` | The status sent to the client, or null when none was sent |
| `error_code` | A code of the error table, or null |
| `failed_step` | `credentials` when that step failed, else null |
| `upstream_attempts` | 0 or 1 |
| `upstream_status` | The provider's status, or null |
| `usage` | The disjoint counters `input`, `cache_read`, `cache_write`, `output` and `reasoning`, or null |
| `usage_error` | Null, or `inconsistent` when the provider's block does not give non-negative counters |
| `raw_usage` | The provider's usage block exactly as received, or null |
| `started_at`, `upstream_headers_at`, `ended_at` | Times in UTC, RFC 3339 with milliseconds; the second one null when no provider answer arrived |

**Outcomes.** `ok`: a provider answer with a status from 200 to 299 was delivered whole. `error`: the client was answered an error of the table before any streaming began, a provider's error status included. `upstream_stream_error`: after the client's 200, the stream broke, went silent, carried a provider's error event or ended without `[DONE]`. `client_disconnect`: the client left first. `cancelled`: the engine stopped the call, at shutdown.

**What an event holds,** where the table leaves a choice; each is the stricter reading, and widening one later is a compatible change:

- `call_id` is 32 lowercase hexadecimal characters: 128 random bits from the operating system's secure source, so it cannot be guessed. `client_request_id` is the echoed value, 1 to 128 visible ASCII characters. `tenant` follows the tenant's name rule.
- `model` and `deployment` are both set or both null. `model` is the `model_name` of the chosen deployment, never the text the client sent, and never `"*"`.
- `error_code` is a code of the table. `failed_step` is `credentials` only with `step_failed`.
- The fields agree with each other: `ok` has a status from 200 to 299 and no `error_code`; `error` has a status and an `error_code` other than `upstream_stream_error`; `upstream_stream_error` goes with status 200 and the code `upstream_stream_error`, and only with them; `upstream_error` has an `upstream_status`; a call with no `upstream_attempts` has no `upstream_status` and no `upstream_headers_at`; `inconsistent` has no counters; counters and `usage_error` come with the `raw_usage` they were read from.
- `raw_usage` is a JSON object, copied when the event is built: later changes to the provider's parsed block do not reach it. It holds finite numbers only, at most 32 levels deep.
- Times carry their time zone and are written in UTC as `2026-12-09T08:15:30.123Z`, the milliseconds truncated. They never go backwards: `started_at`, then `upstream_headers_at`, then `ended_at`.
- An event that breaks one of these rules is refused when it is built, with a message that names the field and never shows the value.
- A line is one JSON object, compact, its keys in the order of the table, ending in `\n`. It is ASCII only: every other character is written as a `\u` escape, so no value can put a raw line break, `U+2028` included, inside a line. ASCII is valid UTF-8.

**Disjoint counters,** from the OpenAI usage block:

| Counter | Source |
|---|---|
| `cache_read` | `prompt_tokens_details.cached_tokens`, or 0 |
| `cache_write` | `prompt_tokens_details.cache_write_tokens`, or 0 |
| `input` | `prompt_tokens` − `cache_read` − `cache_write` |
| `reasoning` | `completion_tokens_details.reasoning_tokens`, or 0 |
| `output` | `completion_tokens` − `reasoning`, or 0 for embeddings |

A block without a whole `prompt_tokens`, a chat block without a whole `completion_tokens`, or one whose arithmetic goes negative, gives `usage: null` and `usage_error: "inconsistent"`, with `raw_usage` kept. The engine never estimates a count, and never prices a call (P-12): a provider's `cost` stays inside `raw_usage`.

**Reading the usage,** where the rules above leave a choice (each the stricter reading):

- `raw_usage` is, for an answer that is not streamed, the body's `usage`; for a stream, the `usage` of the last event that carries one, whatever else that event holds. A `usage` that is null or not a JSON object counts as absent.
- A count is whole when it is a JSON integer, zero or more: never a boolean or a number with a fraction, `3.0` included. A negative count is inconsistent.
- A details object (`prompt_tokens_details`, `completion_tokens_details`) or a detail count that is absent or null counts as 0. One of any other kind makes the block inconsistent; it is not read as 0.
- For embeddings, `output` and `reasoning` are 0 and the completion fields are not read: they stay in `raw_usage`.

**The sink.** A JSON Lines file, one line per call, appended and flushed when the call ends, written off the event loop through a bounded queue. When the queue is full the call waits: a lost line is a lost usage count. The queue is drained at shutdown. A write error is logged with the call id and the sink keeps trying with the next event. `format` chooses what is written:

- `event`: the event above.
- `observation-v1`: the projection that observation schema v1 of spec 001 defines (`schema_version`, `call_id`, `client_request_id`, `tenant`, `model`, `outcome`, `upstream_attempts`, `usage`, `raw_usage`), for the calls of `chat.completions` and `embeddings` that have a model. Any other call, a `models` call or a call with no configured model, writes nothing in this format; it still has its event and its log line.

**How the sink writes,** where the paragraph above leaves a choice:

- The file is opened at start, for appending: an existing file is never truncated and keeps its permissions. A file the engine creates has mode `0600` on POSIX; on Windows it takes its directory's permissions. A missing directory, or a path that cannot be opened or is not a regular file, stops the start with an error that names `openroi_llm.events.path` and a reason word (`EACCES`), never the path.
- One writer takes the events from the queue in order and writes each line with one write call, in a thread of the sink's own, so the event loop never waits on the disk. A second call follows only a short write. "Flushed" means handed to the operating system by that call: there is no `fsync`, so a power loss can lose lines the system had not yet stored.
- The queue holds `queue_size` lines. When it is full, the call's `emit` waits: nothing is dropped. An `emit` cancelled while it waits still queues its line.
- A write that fails is logged at ERROR as `event_not_written`, with the call id and the error's symbolic name (`ENOSPC`), or `unexpected`, and the sink writes the next event. If part of the line went out before the failure, the next line starts with a newline so that it stays whole; the broken part stays in the file, where a strict reader, the suite's among them, stops at it.
- At stop the sink takes no more events and drains the queue for at most 10 seconds. Past that, each event not written, whether queued, being written or still waiting to be queued, is logged as `event_not_written` with the reason `drain_timeout`, then one `sink_drain_timeout` line gives their number. A write still running at that point may or may not land; the file is closed after it.
- The sink keeps the file open and never reopens it. A file renamed while open keeps receiving lines under its new name; one deleted on POSIX receives lines nobody can read; on Windows an open file cannot be renamed or deleted. Rotating the file needs a copy and a truncation, or a restart: rotation is not handled in this spec.
- One engine writes one file. Two processes appending to the same file are not supported: on Windows an append is not atomic across processes.
- The sink opens the one local path it is given and calls no network API (§1.11). A path on a network file system is the operator's choice.

### Configuration, version 1

One YAML file, read with a safe loader. Its `model_list` is a documented subset of `litellm_config.yaml` (ADR-007); the engine's own settings live under `openroi_llm`. The loader is strict: an unknown key, here or in the subset, is an error that names the key and never quotes a value. A configuration error stops the start.

```yaml
model_list:
  - model_name: conformance/chat-basic
    litellm_params:
      model: openai/chat-basic            # provider prefix / upstream model
      api_base: http://127.0.0.1:18081/v1
      timeout: 5                          # seconds; default 600

openroi_llm:
  config_version: 1
  tenants:
    - name: tenant-a
      client_credentials: [os.environ/TENANT_A_CLIENT_KEY]
      upstream_credentials:
        "*": os.environ/TENANT_A_UPSTREAM_KEY
        # "conformance/chat-basic": os.environ/OTHER_KEY
  events:
    path: events.jsonl
    format: observation-v1                # or "event"
    queue_size: 1024
  logging:
    path: engine.log                      # optional; standard error by default
    level: INFO
  limits:
    max_body_bytes: 33554432
  http:
    proxy: null                           # or os.environ/NAME
    max_connections: 100                  # per tenant and origin
  # steps:
  #   authenticate: my_package.auth:Authenticate
  #   credentials: my_package.auth:Credentials
```

- `litellm_params.model` must start with `openai/`; the rest, slashes included, is the upstream model. `api_base` is required in this spec. It is an `http` or `https` URL with no userinfo, query or fragment, so that it holds no secret and can be written to events and logs. `litellm_params.api_key` is not accepted: no credential is shared between tenants. `model_name` values are all different.
- Every credential, and the proxy, is written `os.environ/NAME`. A literal value is refused, and so is a variable that is not set at start or is empty; the error names the variable, never its value.
- Tenant names are all different, and so are all credential values across tenants, client and upstream: no credential is shared between tenants. Every tenant has an upstream credential for every configured model, by its name or through `"*"`; a missing one stops the start. At least one tenant is required unless both steps are replaced.
- A relative path is taken from the configuration file's directory.
- `timeout` is a number of seconds greater than 0; it bounds each wait (see the pass-through's timeouts). LiteLLM's documentation describes its own `timeout` in `litellm_params` as the maximum time for the complete response, with a separate `stream_timeout` for the first chunk of a stream, and states no default for it: when a deployment sets none, the proxy-wide `litellm_settings.request_timeout` applies, 6000 seconds unless set ([LiteLLM, timeouts](https://docs.litellm.ai/docs/proxy/timeout); [LiteLLM, all settings](https://docs.litellm.ai/docs/proxy/config_settings); read on 2026-12-05). For a call that is not streamed, the same number can therefore let it run longer here than under LiteLLM.
- The file is read once, at start. Reloading is out of scope.
- The strict loader also refuses the sections of `litellm_config.yaml` this version does not read (`router_settings`, `litellm_settings`, `general_settings`), so an existing LiteLLM file does not start the engine unchanged. Reading more of it later is a compatible change. Whether other tools accept the `openroi_llm` section in a file they also read has not been verified.

**What the loader accepts,** where the rules above leave a choice; each is the stricter reading, and widening one later is a compatible change:

- The file is UTF-8 and holds one YAML document. Anchors, aliases, merge keys (`<<`) and a key written twice in one mapping are refused.
- The top level holds exactly `model_list` and `openroi_llm`. `model_list` has at least one entry; each entry holds exactly `model_name` and `litellm_params`, and `litellm_params` holds `model`, `api_base` and, optionally, `timeout`: any other LiteLLM parameter is refused.
- `model_name` and `model` are visible ASCII without spaces; `model_name` is not `"*"`, and `model` names something after `openai/`. `api_base` has a valid port; its scheme is lowercased and a trailing slash removed.
- `openroi_llm` requires `config_version`, the integer 1, and `events`, with its `path` and `format` (`queue_size` defaults to 1024). `logging`, `limits`, `http` and `steps` may be left out, and each of their keys takes the value of the example above; `logging.level` is one of `DEBUG`, `INFO`, `WARNING`, `ERROR` and `CRITICAL`. Counts are whole numbers greater than 0. Only `http.proxy` accepts `null`. A path is not checked for existence at load.
- `NAME` in `os.environ/NAME` is letters, digits and `_`, not starting with a digit. A credential's value is visible ASCII without spaces; the proxy's value is an `http` or `https` URL, and it is kept as a secret value too.
- A client credential's value appears once in the whole file, and never as an upstream value. An upstream value belongs to one tenant, which may use it for several models. Values are compared by their SHA-256.
- `tenants` may be left out, or empty, only when both steps are replaced. A step is named `package.module:name`, with at least one `.` before the `:`.
- An error names the key path (`model_list[0].litellm_params.api_base`), a line and column, or a variable. A key of `upstream_credentials` other than `"*"`, and a key that is not a plain identifier, is named by its position (`upstream_credentials[#1]`), since it may be text that should not be shown.

**Starting.** `python -m openroi_llm serve --config <file> [--host 127.0.0.1] [--port 4000]`. The server listens on `127.0.0.1` unless told otherwise. On a stop signal it stops accepting calls, lets the calls in flight end for up to 10 seconds, cancels the rest, and drains the sink.

**How the engine starts and stops,** where the paragraph above leaves a choice:

- **Before it listens,** the engine reads the configuration, sets up the log, loads the steps and opens the event file. A failure stops the start with one line on standard error, `openroi-llm: ` and the error's own message, which never holds a value, and exit code 2. Nothing listens, and no event file is created.
- **`--host`** is an IP address, or `localhost` for `127.0.0.1`; **`--port`** is a whole number from 1 to 65535. Anything else is a usage error, exit code 2. The engine binds the socket itself: a port already taken is one line, `openroi-llm: cannot listen on <host> port <port>: <errno name>`, an `internal_error` log line with `where` `startup`, and exit code 1.
- **The ASGI server** is `uvicorn`, HTTP/1.1 through `h11` only: no WebSocket, no lifespan protocol (the engine starts before it), no access log, no `server` header, no proxy headers, and no logging configuration of its own. `engine_started` is written once it listens.
- **The path** is the request's raw path, before percent-decoding: `/v1/%6Dodels` is not a route. The query string is ignored and never sent upstream.
- **The body** is read with `limits.max_body_bytes` enforced while it arrives: a `content-length` over the limit is refused before a byte is read, and a body sent in chunks is given up as soon as it passes the limit. An answer sent before a body was read whole, a 400 for its size or a 401, carries `connection: close`, so that the rest is not read either.
- **A client that leaves** while its body is read, while the engine waits for the provider, or during a stream ends the call at once: the upstream request is closed and the outcome is `client_disconnect`.
- **The stop signals** are SIGINT and SIGTERM, and on Windows Ctrl+C (SIGINT) and Ctrl+Break (SIGBREAK); Windows cannot send SIGTERM to a process, so a service manager stops the engine there with Ctrl+Break. The 10 seconds are `uvicorn`'s graceful shutdown timeout: it stops accepting, closes idle connections, and after 10 seconds cancels the calls still running, which are recorded `cancelled`. A second signal cancels them at once. Then the engine closes its HTTP clients, drains the sink and writes `engine_stopped` with the number of calls cancelled. The process exits 0.
- **What the engine does not answer itself.** A request that is not valid HTTP/1.1 is answered by `uvicorn`: 400, `text/plain`, a fixed text that never repeats the request, and no call id; it leaves a `third_party` log line, no event. A call cancelled at the stop before its answer started is answered by `uvicorn` too, 500 `text/plain` without a call id, and its event says `cancelled` with `status` null.

### Logging, version 1

The engine writes one line per call at INFO, and its own start, stop and error lines, with structured fields only: call id, tenant, route, client model, deployment, status, outcome, error code, failed step and durations. No log statement takes a body, a header value, a provider message or an exception's text. The loggers of the HTTP client and the ASGI server are kept at WARNING or above whatever level the configuration sets, and the ASGI server's access log is off. The canary test does not rely on that cap: it lowers every logger to DEBUG itself.

**How the engine logs,** where the paragraph above leaves a choice:

- A line is one JSON object, ASCII only, ending in `\n`: `time` (UTC, RFC 3339 with milliseconds), `level`, `logger`, `event`, then the fields of that event:
  - `call`, at INFO: `call_id`, `tenant`, `route`, `model`, `deployment`, `stream`, `status`, `outcome`, `error_code`, `failed_step`, `step_failure` (`raised`, `wrong_type`, `invalid_value` or `over_budget`, when a step failed), `upstream_status`, `duration_ms` and `upstream_headers_ms`. It is made from the call's event, so it holds nothing the event could not.
  - `refused`, at INFO, for a request refused before a tenant was known (business rule 5): `call_id`, `route` (null for a path the engine does not serve), `status`, `error_code`, `failed_step` (`authenticate` or null), `step_failure` and `duration_ms`. It has no tenant.
  - `engine_started` (`tenants`, `models`, `event_format`) and `engine_stopped` (`cancelled_calls`), at INFO.
  - `event_not_written` (`call_id`, `reason`), `sink_drain_timeout` (`unwritten`, `drain_timeout_ms`) and `internal_error` (`call_id` or null, `where`, one of `call`, `sink`, `server`, `startup` and `shutdown`, and `error_class`, the name of an exception's class), at ERROR.
- The engine logs only through one function per event. Each takes typed fields, checked when it is called: a value outside its field's shape is refused, with a message that does not show it. There is no function that takes a message. A test reads every module of the engine: only the logging module imports Python's `logging`, and nothing calls `.exception()`, passes `exc_info` or `stack_info`, imports `traceback` or calls `print`.
- Any other record, a third-party library's or one written to the engine's logger without fields, is written as `time`, `level`, `logger` and `event` set to `third_party` or `unstructured`: never its message, its arguments or its traceback, at any level. A logger name outside `[A-Za-z0-9_.-]{1,128}` is written `[other]`. A record that cannot be written is dropped, never printed to standard error as Python does by default.
- The configured level applies to the root logger and the engine's. These loggers are kept at WARNING or above: `asyncio`, `concurrent.futures`, `h11`, `h2`, `hpack`, `httpcore`, `httpx`, `py.warnings` (Python's warnings are sent there), `uvicorn`, `uvicorn.access` and `uvicorn.error`.
- `logging.path` is opened like the event file: appended to, created with mode `0600` on POSIX, and an error names `openroi_llm.logging.path`. Without it, lines go to standard error.
- A line is written by the thread that logs, when it logs: a slow log destination slows the call that logs.

## Business rules

1. **No state shared between tenants on the call path** (§1.12). Each tenant has its own HTTP client per upstream origin, with its own connection pool. No client keeps cookies. This spec has no cache, cooldown, health or limit; when later specs add them, their keys carry tenant and credential.
2. **The configuration is the only source of destinations and credentials.** The HTTP client does not read proxies or `.netrc` from the environment; a proxy comes only from `openroi_llm.http.proxy`. Nothing in a request, body or header, changes a destination or a credential (§1.10).
3. **Metadata only** (§1.8). Prompts, responses, provider messages and tool content never reach a log, an event or an error message the engine writes, at any log level.
4. **No secrets outside environment variables** (§1.9). Credentials are never logged, recorded, echoed or shown by `repr`.
5. **One call, one event.** Every call of an authenticated tenant produces exactly one event, whatever the way it ends. A request refused before a tenant is known (an unknown route or method, a missing or unknown credential, a failure of `authenticate`) leaves one log line and no event, so that a client without a credential cannot fill the sink.
6. **Relay, don't rebuild.** Bodies and stream events reach the client as the provider sent them, except for the three stream exceptions of the pass-through contract.
7. **The core is a library.** `core/`, `providers/`, `usage/` and `config/` import nothing from `server/` or from the ASGI server; the server is a layer on top of one async call function (P-7). `config/` builds on `core/` and `core/` never imports `config/`: the built-in steps name the shape of a tenant they read. The logging module and the event sink import nothing from `config/` either, so that `core/` may log; `core/` hands its events to the shape of a sink and never imports the file sink. A test enforces it.
8. **The adapter interface is internal** in this spec; it is published as version 1 with the second adapter (ADR-003).
9. **The conformance suite gates the call path** (§1.17). It runs in CI against the engine on every pull request.

## Edge cases

- **The client sends `stream: true` on `/v1/embeddings`:** forwarded as is; the provider decides.
- **`stream_options.include_usage` is `false` in the client's request:** set to `true` upstream; the usage-only event is dropped on the way back.
- **The provider sends the usage inside the last content event** (as OpenRouter does): relayed unchanged, read for the event.
- **The provider sends no usage at all:** `usage` and `raw_usage` null; the outcome is whatever the call's was.
- **The provider answers 200 to a streaming call with a JSON body:** relayed as a plain response, usage read from it.
- **The client disconnects while the engine waits for the provider's headers:** the upstream request is abandoned; outcome `client_disconnect`, `status` null.
- **A provider error body that is not JSON:** answered like any provider error, without `upstream_code` or `upstream_type`.
- **A step that runs over its budget:** cancelled, 503 `step_failed`, recorded with the step's name: in the event for `credentials`, in a log line for `authenticate`.
- **The provider sends `set-cookie`:** never relayed, never kept, never sent on a later request.
- **Two configured models with the same `api_base` and different tenants:** each tenant uses its own HTTP client for that origin.

## Acceptance criteria

- [x] An ADR for each decision this spec rests on, in `/docs/Architecture.md`, each dependency in its own commit before it is used: the license (Apache 2.0, P-1), `httpx` for the engine, `uvicorn` as the ASGI server with no framework, `PyYAML` for the configuration, no validation library (P-5), the build, lock and development tools of the engine's package, the steps contract version 1 (P-2, in part) and the per-call event version 1 (P-3)
- [x] A `LICENSE` file and the license field in both packages
- [x] The package installs from the repository root, and passes `ruff` and `mypy --strict`
- [x] The engine passes the conformance suite in CI against a two-tenant profile with a record source (`format: observation-v1`) and a log source: every applicable case `pass`, none `fail`, none `not_verifiable`; ISO-5 and ISO-6 `not_applicable`; the attacker endpoint never contacted. The profile and the configuration it runs with are committed
- [x] The engine's own tests replay every v1 recording: bodies equal as JSON, stream events byte for byte
- [x] Tests for each refused field, each header allowlist, each code of the error table, each outcome, the usage counters of each recording, cookie and pool isolation between tenants, and the library boundary of business rule 7
- [x] A canary test: calls made with every logger forced to DEBUG, third-party ones included, leave the canary in no log line and no event
- [x] A test with a synthetic stream in OpenAI's own shape, which the v1 corpus does not hold: a usage-only event with an empty `choices` list is dropped or relayed as the client asked
- [x] A lock file with hashes for the engine's package, and its CI workflow with actions pinned by SHA (Constitution §1.19, ADR-016)
- [x] Coverage of the engine's core is at least 80%
- [x] `/docs/Architecture.md` §1 and §2 updated for the modules and contracts this spec fixes
- [x] A `README` section on running the engine
- [x] This spec and the index are updated

**Evidence at closing,** one line per criterion, in the order above:

1. **The ADRs.** ADR-017 to ADR-024 in `docs/Architecture.md` §4:
   - ADR-017 is the license; ADR-018 the package, its build, lock and tools; ADR-019 `httpx`; ADR-020 `uvicorn`; ADR-021 and ADR-024 `PyYAML` and no validation library; ADR-022 the steps contract; ADR-023 the per-call event.
   - Each dependency came in its own commit, before the first module that imports it: PyYAML in e9d47b0 (first used in 4d0c7d4), `httpx` in 53cb9dc (first used in cd0dcc4), `uvicorn` in 4ea026f (first used in d525f7f), pinned to ADR-020's 0.55.0 in d42edbf.
2. **The license.** `LICENSE` and `license = "Apache-2.0"` in both `pyproject.toml` files; `tests/test_package.py`.
3. **Install, `ruff` and `mypy --strict`.** The engine's CI gate, `.github/workflows/engine.yml`, on every pull request.
4. **The conformance suite in CI.** `tests/conformance/` (the profile, the configuration and the test) and the step "Run the engine against the conformance suite" in `engine.yml`.
   - Result: 19 `pass`, 0 `fail`, 2 `not_applicable` (ISO-5, ISO-6), 0 `not_verifiable`, and the attacker endpoint not contacted.
   - Runs: PR 28, and on `main` at d4bb127 (Actions run 49965860494).
5. **Every v1 recording replayed.** `tests/call/test_recordings.py`.
6. **The tests the criterion lists:**
   - each refused field: `tests/call/test_checks.py`;
   - each header allowlist: `tests/call/` and, over real HTTP, `tests/server/test_http.py`;
   - each error code and each outcome: `tests/call/`, `tests/server/` and `tests/core/test_errors.py`;
   - the usage counters: `tests/usage/` and `tests/call/test_recordings.py`;
   - cookie and pool isolation: `tests/providers/test_http.py`;
   - the library boundary: `tests/test_boundaries.py`.
7. **The canary test.** `tests/test_canary.py`: every logger at DEBUG, both event formats, and real HTTP.
8. **The synthetic stream in OpenAI's shape.** `tests/call/test_stub.py`.
9. **The lock and CI.** `uv.lock` with hashes, and the actions pinned by SHA in both workflows.
10. **Coverage.** The core is at 100%, every module of `core/`, and the engine at 99.08% against a floor of 80% that `pytest` enforces.
11. **`docs/Architecture.md` §1 and §2.** Updated in step 11.
12. **The README.** The section "Running the engine"; its example configuration is loaded by `tests/test_readme.py`.
13. **This spec, the plan and the index.** Marked Closed in step 11.

## Out of scope

- Retries, fallbacks, load balancing, health and cooldowns (router spec).
- The other steps of the extension contract, fail-open, and ERR-6 (extension-point spec).
- Configuration reload, `router_settings`, `litellm_settings`, `general_settings`, and the rest of `litellm_config.yaml` (configuration spec).
- The Anthropic and Gemini formats, translation between formats (P-6).
- `/v1/messages`, `/v1/responses` and `/v1/completions` (P-10).
- Response cache, rate limits, virtual keys, budgets and a console (ADR-005).
- Per-tenant model access: every tenant may call every configured model.
- Attribution headers beyond the call id and `x-request-id`, and `traceparent`.
- The LiteLLM hooks adapter (ADR-007), the Python SDK (P-7), masking (ADR-004).
- The overhead budget and its measurement (P-8, §1.15).
- Publishing a package or an image (§1.19).

## Open items after this spec

What this spec leaves open, besides its out-of-scope list. Each is a known limit of version 1 or work for a later spec; none breaks an acceptance criterion.

- **Answers the engine does not write itself.**
  - A request that is not valid HTTP/1.1 is answered by `uvicorn`: 400, `text/plain`, with no call id.
  - A call cancelled at the stop before its answer started is answered 500 `text/plain`, with no call id, and recorded `cancelled` with `status` null.
  - A "shutting down" code of the error table, answered by the engine, would close this.
- **No private certificate authority.** TLS is verified against `certifi`'s certificates only, and a private CA cannot be added.
- **A stream that never ends.** A provider that keeps sending comments keeps a stream alive past `timeout`.
- **The event file.**
  - It is not rotated or reopened.
  - Lines are handed to the system, not `fsync`ed.
  - Two engines must not write one file.
- **The conformance run needs fixed ports.** The run in CI listens on 18080 (the engine), 18081 (the fake provider) and 18082 (the attacker endpoint), because the suite requires fixed ports for an external target. A local run fails if they are taken.
- **The suite's package has no license text.** Its metadata declares Apache-2.0, but `conformance/` holds no `LICENSE` file, so a wheel built from it carries no license text. The repository's `LICENSE` covers the source.
- **LiteLLM files.**
  - An existing `litellm_config.yaml` does not start the engine unchanged: its other sections are refused.
  - Whether other tools accept the `openroi_llm` section has not been verified.
- **Windows.** The engine and its tests run on Windows, but CI runs on Linux only.
  - On Windows a service manager stops the engine with Ctrl+Break, since Windows cannot send it SIGTERM.
- **Pending decisions** in `docs/Architecture.md` §5:
  - P-2 (the other steps, fail-open, the hooks adapter);
  - P-6 (an internal model for translation);
  - P-7 (a Python SDK);
  - P-8 (the overhead budget);
  - P-10 (`/v1/completions`);
  - P-12 (the price catalog);
  - P-13 (masking).
