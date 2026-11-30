"""Shared pieces of the live test."""

from dataclasses import dataclass, field

from procore_harness.procore import TaskItem, TaskItems

MARKER_PREFIX = "[procore-harness live"


@dataclass
class LiveRun:
    """One live run: its adapter, its marker, and every Task Item it opened."""

    tasks: TaskItems
    marker: str
    opened: list[int] = field(default_factory=list)

    def open(self, title: str) -> TaskItem:
        task = self.tasks.open(f"{self.marker} {title}")
        self.opened.append(task.id)
        return task
