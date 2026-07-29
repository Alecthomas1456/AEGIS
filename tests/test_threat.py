from backend.vision.threat import threat_score


def test_zero_distance_zero_speed_unknown():
    # close, stationary unknown: high proximity, low speed
    s = threat_score(0.0, 0.0, 0.0, "unknown")
    assert 35 <= s <= 41


def test_far_zero_unknown():
    s = threat_score(10.0, 0.0, 0.0, "unknown")
    assert s == 0


def test_known_dampening():
    a = threat_score(1.0, 1.0, 1.0, "unknown")
    b = threat_score(1.0, 1.0, 1.0, "known")
    assert b < a * 0.3


def test_watchlist_amplification():
    a = threat_score(1.0, 1.0, 1.0, "unknown")
    b = threat_score(1.0, 1.0, 1.0, "watchlist")
    assert b > a


def test_caps_at_100():
    s = threat_score(0.0, 10.0, 10.0, "watchlist")
    assert s <= 100.0
