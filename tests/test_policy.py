from datetime import datetime, timedelta

from vmbackup.engine import blocks_in, locate
from vmbackup.policy import keep_points, next_run


def test_retention_gfs():
    start = datetime(2026, 12, 20, 1)
    pts = [{"id": str(i), "created": (start - timedelta(days=i)).timestamp()} for i in range(400)]
    keep = keep_points(pts, {"last": 3, "daily": 7, "weekly": 4, "monthly": 6, "yearly": 2})
    assert {str(i) for i in range(7)} <= keep
    assert 14 <= len(keep) <= 20
    assert keep_points(pts, {}) == {"0"}
    assert keep_points([], {"last": 1}) == set()


def test_retention_in_days():
    now = datetime(2026, 12, 20, 12)
    pts = [{"id": str(i), "created": (now - timedelta(hours=6 * i)).timestamp()} for i in range(200)]
    keep = keep_points(pts, {"days": 14, "last": 3}, now.timestamp())
    assert keep == {str(i) for i in range(57)}, "every one of the last 14 days, however many a day"
    assert keep_points(pts, {"days": 14, "last": 3}, now.timestamp() + 100 * 86400) == {"0", "1", "2"}, "never all of them"
    assert len(keep_points(pts, {"days": 14, "weekly": 6}, now.timestamp()) - keep) >= 3


def test_schedule():
    now = datetime(2026, 12, 22, 14, 0).timestamp()  # Tuesday
    assert datetime.fromtimestamp(next_run({"type": "daily", "time": "01:30"}, now)) == datetime(2026, 12, 23, 1, 30)
    assert datetime.fromtimestamp(next_run({"type": "daily", "time": "15:00", "days": [1]}, now)).day == 22
    assert datetime.fromtimestamp(next_run({"type": "daily", "time": "13:00", "days": [1]}, now)).day == 29
    assert next_run({"type": "manual"}, now) is None
    assert next_run({"type": "interval", "hours": 6}, now) == now + 21600


def test_block_rounding():
    mb = 1 << 20
    assert blocks_in([(mb - 1, 2)], 10) == {0, 1}
    assert blocks_in([(mb, mb)], 10) == {1}
    assert blocks_in([(9 * mb, 5 * mb)], 10) == {9}
    assert blocks_in([(0, 0)], 10) == set()


def test_locate():
    lin = [{"id": "a", "name": "/"}, {"id": "b", "name": "/var"}, {"id": "c", "name": "/var/log"}]
    assert locate(lin, "/etc") == [("a", "/etc", "/")]
    assert locate(lin, "/var/lib") == [("b", "/lib", "/var")]
    assert {x[0] for x in locate(lin, "/")} == {"a", "b", "c"}
    assert {x[0] for x in locate(lin, "/var")} == {"b", "c"}
    win = [{"id": "x", "name": "C:"}, {"id": "y", "name": "D:"}]
    assert locate(win, r"d:\Data\x") == [("y", "/Data/x", "/D:")]
