"""Offline benchmark. From the plugin root run
PYTHONPATH=pet/mimi_app/src python -B scripts/verify/benchmark_snapshot.py
"""

import hashlib
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from timeit import repeat
from unittest.mock import patch

from mimi_pet.companion import CompanionService, FocusSession, Notice, Reminder
from mimi_pet.companion_ipc import CompanionPipe
from mimi_pet.companion_protocol import CompanionActions
from mimi_pet.expansion_hub import ExpansionHub


def fixture(root: Path) -> CompanionActions:
    paths = {f"MIMI_{key}_PATH": str(root / f"{key}.json")
             for key in ("NOTES", "TASKS", "HEALTH", "WRAPUP", "SCENE")}
    notes = [{"id": str(i), "body": f"便签 {i}", "updated_at": i * 97 % 1000,
              "pinned": i % 37 == 0} for i in range(1000)]
    tasks = [{"id": str(i), "title": f"任务 {i}", "updated_at": i * 97 % 1000,
              "status": "completed", "steps": [{"id": "1", "text": "已办", "status": "done"}]}
             for i in range(1000)]
    tasks.append({"id": "current", "title": "进行中", "status": "active",
                  "steps": [{"id": "1", "text": "写初稿"}, {"id": "2", "text": "校对"}]})
    for name, data in (("NOTES", {"notes": notes}), ("TASKS", {"tasks": tasks, "active_id": "current"})):
        Path(paths[f"MIMI_{name}_PATH"]).write_text(json.dumps({"schema_version": 1, **data}), encoding="utf-8")
    actions = CompanionActions(CompanionService())
    with patch.dict(os.environ, {"APPDATA": str(root), **paths}):
        actions.hub = ExpansionHub(clock=lambda: 1_750_000_000.0)
    snapshot = actions.hub.snapshot()
    assert snapshot["notes"]["count"] == snapshot["tasks"]["completed_count"] == 1000
    assert actions.snapshot()["expansion"]["task"]["id"] == "current"
    return actions


def report(label, fn):
    duration = median(repeat(fn, number=200, repeat=7)) / 200
    print(f"{label:<26} {duration * 1e6:9.2f} us/call")


def main():
    with TemporaryDirectory() as tmp:
        actions = fixture(Path(tmp))
        pipe = CompanionPipe(actions, lambda: None)
        print("1000 notes, 1000 completed tasks, 1 active task. Median of 7 x 200 warm calls.")
        report("hub.snapshot", actions.hub.snapshot)
        for count in (0, 100):
            if count:
                service = actions.service
                service.focus = FocusSession("timer", "focus", 1500, 1199.5)
                service.reminders = [Reminder(str(i), "提醒", 1_750_000_000.0 - i) for i in range(count)]
                service.notices = [Notice(str(i), "通知", float(i), "update", delivered=True) for i in range(count)]
            encoded = json.dumps(actions.snapshot(), ensure_ascii=True, allow_nan=False).encode()
            print(f"{count} reminders + {count} notices. Snapshot SHA256 {hashlib.sha256(encoded).hexdigest()}")
            report("actions.snapshot", actions.snapshot)
            report("state frame + json.dumps", lambda: json.dumps(
                pipe._state_frame("state"), ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
