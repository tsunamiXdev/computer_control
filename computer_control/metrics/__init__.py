"""Measurement framework for input motion: record what the motor layer sends, extract features,
and report their distributions.

    from computer_control import Controller
    from computer_control.backends import default_backend
    from computer_control.metrics import RecordingBackend, summarize

    rec = RecordingBackend(default_backend())
    with Controller(rec, motor="advance-movement") as cc:
        ...                                   # any actions
    report = summarize(rec.records, targets=cc.click_targets)
    print(report.to_markdown())

The report is descriptive: it measures, it does not score or judge. Published human values are
listed as literature context only.

Command line: ``python -m computer_control.metrics recording.jsonl [--json]``.
"""

from .features import Click, Keys, Movement, Ordering, Scrolling, clicks, keys, movement_features, ordering, \
    scrolling, split_movements
from .record import Record, RecordingBackend, from_timeline, load, save
from .report import LITERATURE, Dist, Report, summarize

__all__ = ["Click", "Dist", "Keys", "LITERATURE", "Movement", "Ordering", "Record", "RecordingBackend", "Report",
           "Scrolling", "clicks", "from_timeline", "keys", "load", "movement_features", "ordering", "save",
           "scrolling", "split_movements", "summarize"]
