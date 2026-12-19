"""Record numbers: MM-YY-ACR-NNN, counter per acronym restarts every month (GST)."""
from datetime import datetime

from pulse import timefmt
from pulse.db import get_db
from pulse.records import RecordRepository


def test_counter_resets_each_month(app, monkeypatch):
    with app.app_context():
        repo = RecordRepository(get_db(), app.config["UPLOAD_PATH"])
        monkeypatch.setattr(timefmt, "now_local", lambda: datetime(2026, 12, 30, 10, 0))
        assert repo.next_number("im") == "12-26-IM-001"
        assert repo.next_number("IM") == "12-26-IM-002"
        assert repo.next_number("PM") == "12-26-PM-001"
        assert repo.preview_number("IM") == "12-26-IM-003"
        monkeypatch.setattr(timefmt, "now_local", lambda: datetime(2027, 1, 2, 9, 0))
        assert repo.preview_number("IM") == "01-27-IM-001"
        assert repo.next_number("IM") == "01-27-IM-001"
        assert repo.next_number("IM") == "01-27-IM-002"
