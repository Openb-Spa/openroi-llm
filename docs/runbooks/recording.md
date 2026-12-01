# Runbook — recording and re-recording

How wire recordings are made, reviewed and replaced. It applies to everything under `tests/fixtures/recorded/`.

The rules come from the Constitution (§1.9, §1.18, §2 "Wire recordings", §3) and from spec 001 (business rules 5, 6, 7, 10 and 11).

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

The file is written to `tests/fixtures/recorded/<provider>/<model>/<case>.json`. `--provider` defaults to `openai`. For another OpenAI-compatible provider, pass `--provider`, `--base-url` and `--key-env`.

What the recorder does on its own:

- It builds the request only from the case table and the prompt catalog. There is no option that takes prompt text.
- It sends the key in one header and writes it nowhere. Headers outside the allowlists are not part of a recording and are left out.
- It runs the recording checker on the result and writes nothing if the checker has a finding. It prints the rule and the place, never the value.
- It never overwrites a file.
- It makes one attempt, with a timeout, and does not retry.

Notes on particular cases:

- `chat-cached-prompt` sends the same request twice. The first response is discarded and never written. The second is recorded only if it reports cached tokens; otherwise nothing is written, and the case is run again.
- `error-401` does not use your key. It sends the suite's synthetic key, because a provider repeats part of a rejected key in its error.
- `models-list` returns the account's model list. If the account owns models, their owner ids are account identifiers and the recorder refuses the result. Record this case with an account that owns none.

## When the recorder refuses

A refusal is not an error to work around. Nothing is rewritten by hand to make a recording pass.

- **A checker finding** (`key-pattern`, `account-identifier` and the others): read the rule and the place it names. If the response holds something that identifies the account or looks like a secret, the recording cannot be published as it is. If you believe the finding is a false positive, open an issue with the rule id and the place, without the value; a change to the checker goes through its own reviewed PR.
- **Unexpected status or shape**: the provider did not answer as the case expects. Check the model name and the account's access, then run the case again.
- **File already exists**: see "Re-recording" below.

## Review

Every new recording is reviewed by an Openb maintainer in the PR that adds it. The checker in CI does not replace this review. The reviewer reads the whole file and confirms that:

1. The request text is the catalog's and nothing else.
2. There is no key, no token, no cookie, and no organization, user or project id, in any header, body or stream event.
3. The response holds no text that could come from a person or a customer.
4. The metadata is right: provider, model, date, case, `synthetic_fault`.

`synthetic_fault` recordings (429, 503, broken stream, timeout) are written by hand from a real recording, not made by the recorder. They get the same review, and the PR says which real recording each one was derived from.

## Re-recording

Recordings are immutable. A recording that is in `main` is never edited and never replaced in place; the recorder refuses to overwrite it.

A new recording of the same case is a new file. The path has no date in it, so today an old and a new recording of the same case can coexist only under a different model name, which is the usual situation: a provider's format changes together with a new model version.

**Open point.** Re-recording the same case against the same model name has no place in the current path layout, because both files would be `<provider>/<model>/<case>.json`. This is undecided. Until it is decided, do not delete or rename an existing recording to make room: raise it in the PR.

## After recording

1. Run the checker over the whole directory: `uv run python -m openroi_llm_conformance.recordings.check ../tests/fixtures/recorded`.
2. Commit only the new recording files, by path.
3. Unset the variable and revoke the key.
