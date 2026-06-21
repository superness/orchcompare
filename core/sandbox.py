"""Isolated per-cell workspace provisioning.

Each (tool, task, trial) gets a fresh copy of the task's seed `workspace/` so
tools never contaminate each other. No git is used in this tree (plain copy).
"""
from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def input_hash(prompt: str, workspace_src: Optional[str]) -> str:
    """Stable hash of the task prompt + seed workspace file contents."""
    h = hashlib.sha256()
    h.update(prompt.encode("utf-8"))
    if workspace_src and os.path.isdir(workspace_src):
        for root, _dirs, files in os.walk(workspace_src):
            for name in sorted(files):
                p = os.path.join(root, name)
                rel = os.path.relpath(p, workspace_src).replace("\\", "/")
                h.update(rel.encode("utf-8"))
                with open(p, "rb") as fh:
                    h.update(fh.read())
    return h.hexdigest()[:16]


@dataclass
class Sandbox:
    path: str           # isolated workspace dir the tool operates in
    cell_dir: str       # parent dir holding workspace + logs for this cell
    logs_dir: str       # where adapters write raw tool logs
    started_at: str = ""

    def log_path(self, name: str) -> str:
        return os.path.join(self.logs_dir, name)


def provision(run_root: str, tool: str, task_id: str, trial: int,
              workspace_src: Optional[str]) -> Sandbox:
    """Create runs/<run>/<tool>/<task>/<trial>/{workspace,logs} and seed it."""
    cell_dir = os.path.join(run_root, tool, task_id, f"trial{trial}")
    ws = os.path.join(cell_dir, "workspace")
    logs = os.path.join(cell_dir, "logs")
    if os.path.exists(cell_dir):
        shutil.rmtree(cell_dir, ignore_errors=True)
    os.makedirs(logs, exist_ok=True)
    if workspace_src and os.path.isdir(workspace_src):
        shutil.copytree(workspace_src, ws)
    else:
        os.makedirs(ws, exist_ok=True)
    return Sandbox(path=ws, cell_dir=cell_dir, logs_dir=logs, started_at=utcnow_iso())


def cleanup(sb: Sandbox, keep: bool = True) -> None:
    """Cleanup policy: keep on failure for debugging (default keep=True)."""
    if not keep:
        shutil.rmtree(sb.cell_dir, ignore_errors=True)
