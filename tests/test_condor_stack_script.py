"""Contract tests for deploy/condor-stack.sh using stubbed system binaries."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "condor-stack.sh"


def _make_stub(bin_dir: Path, name: str, body: str) -> Path:
    p = bin_dir / name
    p.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


@pytest.fixture
def mock_env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "calls.log"
    hb_dir = tmp_path / "hummingbot-api"
    hb_dir.mkdir()
    (hb_dir / "docker-compose.yml").write_text("services: {}\n")
    plist = tmp_path / "com.condor.app.plist"
    plist.write_text("<plist/>\n")

    # Stub docker: succeeds for info/compose/ps and logs calls
    _make_stub(
        bin_dir,
        "docker",
        f"""
echo "docker $*" >> "{call_log}"
if [[ "${{1:-}}" == "info" ]]; then
  if [[ -f "{tmp_path}/docker_down" ]]; then
    if [[ -f "{tmp_path}/docker_opened" ]]; then
      echo "27.0.0"
      exit 0
    fi
    exit 1
  fi
  echo "27.0.0"
  exit 0
fi
exit 0
""",
    )
    _make_stub(
        bin_dir,
        "open",
        f"""
echo "open $*" >> "{call_log}"
touch "{tmp_path}/docker_opened"
exit 0
""",
    )
    _make_stub(
        bin_dir,
        "launchctl",
        f"""
echo "launchctl $*" >> "{call_log}"
if [[ "${{1:-}}" == "list" ]]; then
  echo "1234\t0\tcom.condor.app"
fi
exit 0
""",
    )
    _make_stub(
        bin_dir,
        "curl",
        f"""
echo "curl $*" >> "{call_log}"
for arg in "$@"; do
  if [[ "$arg" == *"/webhooks/health/ready"* ]]; then
    if [[ -f "{tmp_path}/condor_not_ready" ]]; then
      echo '{{"status":"not_ready","checks":{{"sqlite":true,"worker_heartbeat":true,"reconcile_complete":false,"web_url":true}},"reasons":["reconcile_complete"]}}'
      exit 22
    fi
    echo '{{"status":"ok","checks":{{"sqlite":true,"worker_heartbeat":true,"reconcile_complete":true,"web_url":true}},"reasons":[]}}'
    exit 0
  fi
  if [[ "$arg" == *":8000"* ]]; then
    if [[ -f "{tmp_path}/hb_down" ]]; then
      exit 7
    fi
    echo "ok"
    exit 0
  fi
done
exit 0
""",
    )
    _make_stub(
        bin_dir,
        "tailscale",
        f"""
echo "tailscale $*" >> "{call_log}"
echo "https://demo.ts.net (funnel on)"
exit 0
""",
    )

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    env["CONDOR_REPO_DIR"] = str(SCRIPT.parent.parent)
    env["HB_API_DIR"] = str(hb_dir)
    env["CONDOR_PLIST"] = str(plist)
    env["CONDOR_STACK_TIMEOUT"] = "3"
    return env, call_log, tmp_path


def _run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
    )


def test_help_lists_core_subcommands(mock_env):
    env, _, _ = mock_env
    res = _run(["help"], env)
    assert res.returncode == 0
    for cmd in ("up", "restart", "status", "stop", "logs", "rebuild"):
        assert cmd in res.stdout


def test_unknown_command_exits_nonzero(mock_env):
    env, _, _ = mock_env
    res = _run(["bogus"], env)
    assert res.returncode != 0


def test_up_opens_docker_when_down_then_starts_hb_before_condor(mock_env):
    env, call_log, tmp_path = mock_env
    (tmp_path / "docker_down").write_text("1")

    res = _run(["up"], env)
    assert res.returncode == 0, res.stderr + res.stdout
    calls = call_log.read_text().splitlines()

    open_idx = next(i for i, c in enumerate(calls) if c.startswith("open "))
    hb_idx = next(i for i, c in enumerate(calls) if "compose" in c and "up -d" in c)
    condor_idx = next(i for i, c in enumerate(calls) if "launchctl kickstart" in c)
    assert open_idx < hb_idx < condor_idx


def test_restart_restarts_hb_before_kickstarting_condor(mock_env):
    env, call_log, _ = mock_env
    res = _run(["restart"], env)
    assert res.returncode == 0, res.stderr + res.stdout
    calls = call_log.read_text().splitlines()

    hb_idx = next(
        i
        for i, c in enumerate(calls)
        if "compose" in c and ("up -d --force-recreate" in c or "restart" in c)
    )
    condor_idx = next(i for i, c in enumerate(calls) if "launchctl kickstart" in c)
    assert hb_idx < condor_idx


def test_status_reports_healthy_and_degraded(mock_env):
    env, _, tmp_path = mock_env
    ok = _run(["status"], env)
    assert ok.returncode == 0
    assert "UP" in ok.stdout
    assert "READY" in ok.stdout
    assert "http://127.0.0.1:7777" in ok.stdout
    assert "http://127.0.0.1:7777/webhooks" in ok.stdout
    assert "https://demo.ts.net" in ok.stdout
    assert "https://demo.ts.net/webhooks" in ok.stdout

    (tmp_path / "hb_down").write_text("1")
    (tmp_path / "condor_not_ready").write_text("1")
    bad = _run(["status"], env)
    assert bad.returncode != 0
    assert "DOWN" in bad.stdout


def test_open_launches_dashboard_in_browser(mock_env):
    env, call_log, _ = mock_env
    res = _run(["open"], env)
    assert res.returncode == 0, res.stderr + res.stdout
    calls = call_log.read_text().splitlines()
    assert any(c == "open http://127.0.0.1:7777" for c in calls)


def test_stop_stops_condor_then_hummingbot(mock_env):
    env, call_log, _ = mock_env
    res = _run(["stop"], env)
    assert res.returncode == 0, res.stderr + res.stdout
    calls = call_log.read_text().splitlines()

    condor_idx = next(i for i, c in enumerate(calls) if "launchctl bootout" in c)
    hb_idx = next(i for i, c in enumerate(calls) if "compose" in c and "stop" in c)
    assert condor_idx < hb_idx
