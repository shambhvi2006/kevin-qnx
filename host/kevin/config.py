"""Thresholds and budgets (kevin.yaml). See kevin.example.yaml for documentation."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    # priority inversion
    "min_block_us": 500,        # ignore blocks shorter than this
    "min_inversion_us": 200,    # middle-priority thread must run at least this long
    "high_block_us": 1000,      # blocked longer than this -> severity high
    # deadlocks
    "min_cycle_ms": 50,
    # starvation
    "max_ready_ms": 50,
    # slow IPC: default server reply budget
    "slow_ipc_us": 2000,
    "slow_ipc_min_client_prio": 25,
    # period inference for threads without a configured period
    "periodic": {"min_activations": 20, "max_cv": 0.25},
    # interrupt entry -> IST thread running (per-IRQ overrides: irqs: {<n>: {max_latency_us}})
    "irq_latency_us": 500,
    "irqs": {},
    # per-thread budgets: name -> {period_ms, deadline_ms, max_latency_ms}
    "threads": {},
    # per-server budgets: process name -> {max_reply_ms}
    "servers": {},
}


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULTS)
    if path is not None:
        with Path(path).open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected a mapping at top level")
        cfg = _merge(cfg, data)
    if overrides:
        cfg = _merge(cfg, overrides)
    return cfg


def thread_budget(cfg: dict[str, Any], label: str) -> dict[str, Any] | None:
    """Look up a per-thread budget by 'proc/thread' label or bare thread name."""
    threads = cfg.get("threads") or {}
    if label in threads:
        return threads[label]
    short = label.split("/", 1)[-1]
    return threads.get(short)
