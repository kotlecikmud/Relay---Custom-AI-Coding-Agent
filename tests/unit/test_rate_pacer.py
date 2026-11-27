from backend.providers import rate_pacer as rp


def test_probe_goes_down_by_a_tenth_every_ten_good_calls():
    s = rp.PacerState()
    for _ in range(30):
        rp.record_success(s)
    assert s.probe == 1.7 and len(s.samples) == 30


def test_rate_limit_adds_two_tenths_and_never_from_below_the_limit():
    s = rp.PacerState()
    for _ in range(30):
        rp.record_success(s)
    limit = s.limit
    rp.record_rate_limit(s)
    assert s.probe == round(max(1.7, limit) + 0.2, 3) and s.streak == 0


def test_window_keeps_200_values_and_limit_is_their_median():
    s = rp.PacerState()
    for _ in range(500):
        rp.record_success(s)
    assert len(s.samples) == 200 and s.limit == rp.median(s.samples)


def test_never_below_zero():
    s = rp.PacerState(probe=0.05)
    for _ in range(50):
        rp.record_success(s)
    assert s.probe == 0.0
