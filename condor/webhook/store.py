"""Persist webhook strategies as YAML files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from condor.webhook.models import WebhookStrategy, strategy_from_dict, validate_strategy
from condor.webhook.secrets import generate_secret, hash_secret, verify_secret


def default_strategies_dir() -> Path:
    return Path("config") / "webhook_strategies"


@dataclass(frozen=True)
class BrokenStrategy:
    strategy_id: str
    error: str


class StrategyStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or default_strategies_dir()
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, strategy_id: str) -> Path:
        return self.directory / f"{strategy_id}.yml"

    def list(self) -> list[WebhookStrategy]:
        ok, _broken = self.list_with_errors()
        return ok

    def list_with_errors(self) -> tuple[list[WebhookStrategy], list[BrokenStrategy]]:
        ok: list[WebhookStrategy] = []
        broken: list[BrokenStrategy] = []
        for path in sorted(self.directory.glob("*.yml")):
            sid = path.stem
            try:
                ok.append(self.get(sid))
            except Exception as e:
                broken.append(BrokenStrategy(strategy_id=sid, error=str(e)))
        return ok, broken

    def get(self, strategy_id: str) -> WebhookStrategy:
        path = self._path(strategy_id)
        if not path.exists():
            raise KeyError(strategy_id)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return strategy_from_dict(data)

    def exists(self, strategy_id: str) -> bool:
        return self._path(strategy_id).exists()

    def is_loadable(self, strategy_id: str) -> bool:
        if not self.exists(strategy_id):
            return False
        try:
            self.get(strategy_id)
            return True
        except Exception:
            return False

    def save(self, strategy: WebhookStrategy) -> WebhookStrategy:
        validate_strategy(strategy)
        path = self._path(strategy.strategy_id)
        path.write_text(
            yaml.safe_dump(strategy.to_storage_dict(), sort_keys=False),
            encoding="utf-8",
        )
        return strategy

    def create(self, data: dict[str, Any]) -> tuple[WebhookStrategy, str]:
        strategy_id = str(data.get("strategy_id") or "").strip()
        if not strategy_id:
            raise ValueError("strategy_id is required")
        if self.exists(strategy_id):
            if self.is_loadable(strategy_id):
                raise FileExistsError(strategy_id)
            # Orphan / unloadable YAML still blocks the id — recreate in place.
            self._path(strategy_id).unlink(missing_ok=True)
        secret = generate_secret()
        payload = dict(data)
        payload["strategy_id"] = strategy_id
        payload["secret"] = secret
        payload["secret_hash"] = hash_secret(secret)
        if not payload.get("controller_id"):
            payload["controller_id"] = f"tv_webhook_{strategy_id}"
        strategy = strategy_from_dict(payload)
        self.save(strategy)
        return strategy, secret

    def update(self, strategy_id: str, data: dict[str, Any]) -> WebhookStrategy:
        existing = self.get(strategy_id)
        merged = existing.to_storage_dict()
        # Never overwrite secret via generic update
        data = {k: v for k, v in data.items() if k not in {"secret", "secret_hash", "strategy_id"}}
        merged.update(data)
        merged["strategy_id"] = strategy_id
        merged["secret_hash"] = existing.secret_hash
        merged["secret"] = existing.secret
        strategy = strategy_from_dict(merged)
        return self.save(strategy)

    def rotate_secret(self, strategy_id: str) -> tuple[WebhookStrategy, str]:
        strategy = self.get(strategy_id)
        secret = generate_secret()
        strategy.secret = secret
        strategy.secret_hash = hash_secret(secret)
        self.save(strategy)
        return strategy, secret

    def delete(self, strategy_id: str) -> None:
        path = self._path(strategy_id)
        if not path.exists():
            raise KeyError(strategy_id)
        path.unlink()

    def authenticate(self, strategy_id: str, secret: str) -> WebhookStrategy:
        strategy = self.get(strategy_id)
        if not verify_secret(secret, strategy.secret_hash):
            raise PermissionError("invalid webhook secret")
        return strategy
