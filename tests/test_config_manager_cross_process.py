"""Cross-process config.yml sync and locking (PR #337).

Ported from upstream hummingbot/condor commits 24fb8ec5 and 17959c3d.
"""

import os
import threading

import pytest
import yaml

from config_manager import ConfigManager, _merge_changes

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

BASE_CONFIG = {
    "servers": {"local": {"host": "localhost", "port": 8000}},
    "default_server": "local",
    "admin_id": 111,
    "users": {111: {"user_id": 111, "role": "admin"}},
    "server_access": {},
    "chat_defaults": {},
    "user_preferences": {},
    "version": 1,
}


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("utils.config.ADMIN_USER_ID", 111)
    path = tmp_path / "config.yml"
    path.write_text(yaml.dump(BASE_CONFIG, sort_keys=False))
    return path


def _bump_mtime(path, delta_ns: int = 2_000_000_000):
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + delta_ns))


def test_external_write_is_visible_on_next_read(config_path):
    a = ConfigManager(str(config_path))
    b = ConfigManager(str(config_path))

    a._store["chat_defaults"][42] = "local"
    a._save_config()
    _bump_mtime(config_path)

    assert b._data["chat_defaults"] == {42: "local"}


def test_disjoint_writes_from_two_processes_both_survive(config_path):
    a = ConfigManager(str(config_path))
    b = ConfigManager(str(config_path))

    a._store["chat_defaults"][42] = "local"
    a._save_config()
    _bump_mtime(config_path)

    b._store["users"][222] = {"user_id": 222, "role": "user"}
    b._save_config()

    on_disk = yaml.safe_load(config_path.read_text())
    assert on_disk["chat_defaults"] == {42: "local"}
    assert 222 in on_disk["users"]


def test_a_reference_held_across_a_refresh_still_writes_to_live_state(config_path):
    a = ConfigManager(str(config_path))
    b = ConfigManager(str(config_path))

    users = b._store["users"]
    a._store["users"][222] = {"user_id": 222, "role": "user"}
    a._save_config()
    _bump_mtime(config_path)

    b.reload()
    users[333] = {"user_id": 333, "role": "pending"}
    b._save_config()

    on_disk = yaml.safe_load(config_path.read_text())
    assert set(on_disk["users"]) == {111, 222, 333}


def test_an_unreadable_file_mid_run_keeps_the_in_memory_state(config_path):
    cm = ConfigManager(str(config_path))
    config_path.write_text("servers: {local: [unclosed\n")
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(config_path.read_text())
    _bump_mtime(config_path)

    assert cm._data["servers"] == BASE_CONFIG["servers"]


def test_a_server_changed_by_another_process_drops_its_cached_client(config_path):
    dashboard = ConfigManager(str(config_path))
    mcp = ConfigManager(str(config_path))
    stale = object()
    dashboard._clients["local"] = (stale, 0.0)

    mcp._store["servers"]["local"]["host"] = "10.0.0.2"
    mcp._save_config()
    _bump_mtime(config_path)

    assert dashboard.get_server("local")["host"] == "10.0.0.2"
    assert "local" not in dashboard._clients


def test_an_unchanged_server_keeps_its_cached_client(config_path):
    dashboard = ConfigManager(str(config_path))
    mcp = ConfigManager(str(config_path))
    client = object()
    dashboard._clients["local"] = (client, 0.0)

    mcp._store["chat_defaults"][42] = "local"
    mcp._save_config()
    _bump_mtime(config_path)

    assert dashboard._data["chat_defaults"] == {42: "local"}
    assert dashboard._clients["local"][0] is client


@pytest.mark.skipif(fcntl is None, reason="POSIX file locks only")
def test_startup_waits_for_a_save_in_progress(config_path):
    lock_path = str(config_path) + ".lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    built = []
    t = threading.Thread(target=lambda: built.append(ConfigManager(str(config_path))))
    try:
        t.start()
        t.join(0.3)
        assert not built, "loaded while another process held the lock"
        data = yaml.safe_load(config_path.read_text())
        data["chat_defaults"][99] = "local"
        config_path.write_text(yaml.dump(data, sort_keys=False))
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    t.join(5)

    assert built[0]._data["chat_defaults"] == {99: "local"}


def test_a_save_while_loading_does_not_deadlock_on_our_own_lock(config_path):
    data = dict(BASE_CONFIG, users={})  # admin missing: loading saves it back
    config_path.write_text(yaml.dump(data, sort_keys=False))

    cm = ConfigManager(str(config_path))

    assert 111 in cm._data["users"]
    assert 111 in yaml.safe_load(config_path.read_text())["users"]


@pytest.mark.parametrize(
    "base, ours, theirs, expected",
    [
        ({"k": 1}, {"k": 1}, {"k": 2}, {"k": 2}),
        ({"k": 1}, {"k": 3}, {"k": 1}, {"k": 3}),
        ({"k": 1}, {"k": 3}, {"k": 2}, {"k": 3}),
        ({"k": 1}, {"k": 1}, {}, {}),
        ({"k": 1}, {}, {"k": 1}, {}),
        ({}, {}, {"k": 1}, {"k": 1}),
        (
            {"d": {"a": 1}},
            {"d": {"a": 1, "b": 2}},
            {"d": {"a": 1, "c": 3}},
            {"d": {"a": 1, "b": 2, "c": 3}},
        ),
    ],
)
def test_merge_changes(base, ours, theirs, expected):
    _merge_changes(base, ours, theirs)
    assert ours == expected
