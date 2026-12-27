"""The engine against the conformance suite of spec 001 (spec 002, implementation plan step 10).

The engine runs as it does in production, ``python -m openroi_llm serve``, with a
copy of ``engine.yaml`` in a temporary directory, and the suite runs as its own
command, ``python -m openroi_llm_conformance run``, with a copy of
``profile.toml`` next to it, so that the record source and the log source are
the engine's own event file and log. Only the suite's fake provider and the
recorded corpus are used: no real provider is called and no real key exists.
The credentials are the profile's synthetic keys, handed to the engine through
the environment variables ``engine.yaml`` names.

Every applicable case must ``pass``, none ``fail`` or be ``not_verifiable``;
ISO-5 and ISO-6 are ``not_applicable`` (no cache, no rate limits), and so is ERR-6
(no extension failures declared yet); the attacker
endpoint is never contacted. The suite's summary is printed, and its report is
kept as ``report.json``; with ``OPENROI_CONFORMANCE_REPORT`` set, it is also
copied there, for CI to show.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RECORDINGS = ROOT / "tests" / "fixtures" / "recorded"
ENGINE_PORT = 18080
ENVIRON = {
    "CONFORMANCE_CLIENT_A": "sk-conf-client-a",
    "CONFORMANCE_UPSTREAM_A": "sk-conf-upstream-a",
    "CONFORMANCE_CLIENT_B": "sk-conf-client-b",
    "CONFORMANCE_UPSTREAM_B": "sk-conf-upstream-b",
}
# ERR-6 stays not applicable until the engine has steps to fail: the profile declares
# no extension failures yet (spec 003, step 9).
NOT_APPLICABLE = {"ISO-5", "ISO-6", "ERR-6"}
START_SECONDS = 30
SUITE_SECONDS = 600
STOP_SECONDS = 30


def _log_events(log: Path) -> list[str]:
    if not log.exists():
        return []
    return [json.loads(line)["event"] for line in log.read_text(encoding="ascii").splitlines()]


def _start_engine(directory: Path) -> subprocess.Popen[bytes]:
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP  # so that Ctrl+Break reaches the engine alone
    engine = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "openroi_llm",
            "serve",
            "--config",
            str(directory / "engine.yaml"),
            "--port",
            str(ENGINE_PORT),
        ],
        cwd=directory,
        env={**os.environ, **ENVIRON},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    deadline = time.monotonic() + START_SECONDS
    while "engine_started" not in _log_events(directory / "engine.log"):
        if engine.poll() is not None:
            out, err = engine.communicate()
            raise AssertionError(f"the engine did not start: {err.decode(errors='replace')}")
        assert time.monotonic() < deadline, "the engine did not start in time"
        time.sleep(0.05)
    return engine


def _stop_engine(engine: subprocess.Popen[bytes]) -> tuple[int, bytes, bytes]:
    if sys.platform == "win32":
        os.kill(engine.pid, signal.CTRL_BREAK_EVENT)
    else:
        engine.send_signal(signal.SIGTERM)
    out, err = engine.communicate(timeout=STOP_SECONDS)
    return engine.returncode, out, err


def _run_suite(directory: Path) -> tuple[int, str, dict[str, Any]]:
    report = directory / "report.json"
    suite = subprocess.run(
        [
            sys.executable,
            "-m",
            "openroi_llm_conformance",
            "run",
            "--profile",
            str(directory / "profile.toml"),
            "--recordings",
            str(RECORDINGS),
            "--report",
            str(report),
        ],
        cwd=directory,
        env={name: value for name, value in os.environ.items() if name not in ENVIRON},
        capture_output=True,
        timeout=SUITE_SECONDS,
    )
    summary = suite.stdout.decode("utf-8", errors="replace")
    loaded: dict[str, Any] = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
    return suite.returncode, summary, loaded


def test_the_engine_passes_the_conformance_suite(tmp_path: Path) -> None:
    for name in ("engine.yaml", "profile.toml"):
        shutil.copyfile(HERE / name, tmp_path / name)
    engine = _start_engine(tmp_path)
    try:
        code, summary, report = _run_suite(tmp_path)
    finally:
        if engine.poll() is None:
            stopped, out, err = _stop_engine(engine)
        else:
            stopped, (out, err) = engine.returncode, engine.communicate()
    print(summary)
    copy_to = os.environ.get("OPENROI_CONFORMANCE_REPORT")
    if copy_to and (tmp_path / "report.json").exists():
        shutil.copyfile(tmp_path / "report.json", copy_to)

    assert code == 0, summary
    assert report["result"] == "pass", summary
    assert report["setup_error"] is None
    assert report["preflight"]["result"] == "pass"
    assert report["profile"]["tenants"] == 2
    assert report["isolation_tested"] is True
    assert report["attacker_contacted"] is False
    assert report["attacker_evidence"] == []
    results = {case["id"]: case["result"] for case in report["cases"]}
    assert {case for case, result in results.items() if result == "not_applicable"} == (
        NOT_APPLICABLE
    ), summary
    assert {result for case, result in results.items() if case not in NOT_APPLICABLE} == {
        "pass"
    }, summary
    assert report["summary"]["fail"] == report["summary"]["not_verifiable"] == 0

    assert (stopped, out, err) == (0, b"", b""), err.decode(errors="replace")
    assert _log_events(tmp_path / "engine.log")[-1] == "engine_stopped"
    with httpx.Client() as client:
        try:
            client.get(f"http://127.0.0.1:{ENGINE_PORT}/v1/models", timeout=1)
        except (httpx.ConnectError, httpx.ConnectTimeout):  # Windows retries a refused connect
            pass
        else:
            raise AssertionError("the engine still listens after its stop")
