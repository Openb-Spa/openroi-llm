"""The measurement of the engine's overhead (spec 008, ADR-029).

``python -m tests.overhead`` starts, on loopback and on free ports, a fake upstream
and three engines (no steps; one passing step at every point; five), sends each
call kind to every target in rounds, and reports the time the engine adds: the
engine's quantile minus the same quantile of the direct call, in the same round.

- ``upstream``: the fake upstream, which replays the v1 corpus with no latency.
- ``steps``: the passing step.
- ``client``: a minimal HTTP/1.1 client, so that the client is not what is measured.
- ``run``: the processes, the rounds and the report.

It is not a pytest test: no module here is collected. Nothing leaves loopback,
and the keys are synthetic, in the conformance suite's form.
"""
