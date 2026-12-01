# Runbook — recording and re-recording

How wire recordings are made, reviewed and replaced. It applies to everything under `tests/fixtures/recorded/`.

The rules come from the Constitution (§1.9, §1.18, §2 "Wire recordings", §3) and from spec 001 (business rules 5, 6, 7, 10 and 11).

## Providers

Recordings are per provider. `provider` in the path and in the metadata names the service that was really called. A corpus recorded through a relay that speaks the OpenAI format is labelled with the relay's name, not with the name of the model's vendor, and a corpus recorded from another provider is added beside it, never in its place.

The first corpus was recorded through OpenRouter with OpenAI models, under the provider name `openrouter`:

```
uv run python -m openroi_llm_conformance.recorder \
  --case chat-basic \
  --model openai/gpt-4o-mini-2024-07-18 \
  --provider openrouter \
  --base-url https://openrouter.ai/api/v1 \
  --key-env OPENROUTER_API_KEY \
  --out ../tests/fixtures/recorded
```

The embeddings case of that corpus uses `--model openai/text-embedding-3-small`. A corpus recorded directly from OpenAI can be added beside it under `openai`.

A model name with a `/`, such as `vendor/model`, is passed to `--model` as it is. Its recordings go under `<provider>/vendor/model/`.

## Who records

An Openb maintainer, with an Openb provider account opened for this purpose. Recordings are never made with a customer's account, with a personal account, or with an account that holds production data or fine-tuned models.

The recorder calls a real provider and spends money on that account. It is a development tool: it never runs in CI and no test uses it.

## Before recording

1. Work on a `feat/` branch, as for any change.
2. Install the package: in `conformance/`, run `uv sync --locked`.
3. List the cases: `uv run python -m openroi_llm_conformance.recorder --list-cases`.
4. Put the key in an environment variable of your shell session. The default name is `OPENAI_API_KEY`.
   - Do not type the key as part of a command: it would stay in the shell history. Read it from your password manager into the variable, or use a prompt that does not echo, for example `read -s OPENAI_API_KEY && export OPENAI_API_KEY` in bash.
   - Do not write the key to a file in the repository, to a `.env` file, or to a script.
   - The recorder takes the **name** of the variable (`--key-env`), never the key.
5. Use a key with the smallest scope the provider offers, and revoke it when the recording session ends.

## Recording a case

From `conformance/`:

```
uv run python -m openroi_llm_conformance.recorder \
  --case chat-basic \
  --model <model name> \
  --out ../tests/fixtures/recorded
```

The file is written to `tests/fixtures/recorded/<provider>/<model>/<case>.<date>.json`, where `<date>` is the day of the recording in UTC, written `YYYY-MM-DD`. `--provider` defaults to `openai`. For another OpenAI-compatible provider, pass `--provider`, `--base-url` and `--key-env`.

What the recorder does on its own:

- It builds the request only from the case table and the prompt catalog. There is no option that takes prompt text.
- It sends the key in one header and writes it nowhere. Headers outside the allowlists are not part of a recording and are left out.
- It identifies itself with a neutral user agent, `conformance-recorder`, that names no person, account or machine.
- It runs the recording checker on the result and writes nothing if the checker has a finding. It prints the rule and the place, never the value.
- It never overwrites a file.
- It makes one attempt, with a timeout, and does not retry.

Notes on particular cases:

- `chat-cached-prompt` sends the same request twice. The first response is discarded and never written. The second is recorded only if it reports cached tokens; otherwise nothing is written, and the case is run again.
- `error-401` does not use your key. It sends the suite's synthetic key, because a provider repeats part of a rejected key in its error.
- `models-list` is not part of the v1 corpus and is not recorded for it: its response is large, depends on the account, and no case of the catalog uses it. The recorder can still make it. If it is ever recorded, its file goes in the model directory of the rest of that corpus, and an account that owns models is refused, because their owner ids are account identifiers.

## When the recorder refuses

A refusal is not an error to work around. Nothing is rewritten by hand to make a recording pass.

- **A checker finding** (`key-pattern`, `account-identifier` and the others): read the rule and the place it names. If the response holds something that identifies the account or looks like a secret, the recording cannot be published as it is. If you believe the finding is a false positive, open an issue with the rule id and the place, without the value; a change to the checker goes through its own reviewed PR.
- **Unexpected status or shape**: the provider did not answer as the case expects. Check the model name and the account's access, then run the case again.
- **File already exists**: the case was already recorded today for this model. See "Re-recording" below.

## Review

Every new recording is reviewed by an Openb maintainer in the PR that adds it. The checker in CI does not replace this review. The reviewer reads the whole file and confirms that:

1. The request text is the catalog's and nothing else.
2. There is no key, no token, no cookie, and no organization, user or project id, in any header, body or stream event.
3. The response holds no text that could come from a person or a customer.
4. The metadata is right: provider, model, date, case, `synthetic_fault`.

`synthetic_fault` recordings (429 and 503) are written by hand after the envelope of a real recorded error, not made by the recorder. Their `recorder_version` is `hand-written`. They get the same review, and the PR says which real recording each one was derived from. A broken stream and a timeout are not recordings: the fake provider produces them from a real streaming recording.

## Re-recording

Recordings are immutable. A recording that is in `main` is never edited and never replaced in place; the recorder refuses to overwrite it.

A new recording of the same case is a new file, because the file name carries the date: `chat-basic.2026-12-01.json` and `chat-basic.2027-03-15.json` sit side by side. The suite uses the newest recording of a case by default. Older ones stay in the repository: they are never edited, renamed or removed.

The recorder refuses a second recording of the same case for the same model on the same date. If a recording made today is not good, do not commit it; delete your own uncommitted file and record again. Once a recording is in `main`, a correction is a new recording on a later date.

## After recording

1. Run the checker over the whole directory: `uv run python -m openroi_llm_conformance.recordings.check ../tests/fixtures/recorded`.
2. Commit only the new recording files, by path.
3. Unset the variable and revoke the key.
