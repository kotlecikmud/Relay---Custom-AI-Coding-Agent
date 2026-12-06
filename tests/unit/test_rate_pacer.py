from backend.providers import rate_pacer as rp


def test_delay_goes_down_by_a_tenth_every_ten_good_calls_in_learn_mode():
    s = rp.PacerState()
    for _ in range(30):
        rp.record_success(s)
    assert s.delay == 1.7 and s.learn is True


def test_rate_limit_adds_half_a_second_and_turns_learn_off():
    s = rp.PacerState(delay=1.7, streak=4)
    rp.record_rate_limit(s)
    assert s.delay == 2.2 and s.learn is False and s.streak == 0


def test_learned_state_is_frozen_until_learn_is_switched_on_again():
    s = rp.PacerState(delay=2.0)
    rp.record_rate_limit(s)
    for _ in range(50):
        rp.record_success(s)
    rp.record_rate_limit(s)
    assert s.delay == 2.5 and s.learn is False


def test_never_below_zero_and_never_above_max():
    s = rp.PacerState(delay=0.05)
    for _ in range(50):
        rp.record_success(s)
    assert s.delay == 0.0
    s = rp.PacerState(delay=rp.MAX_DELAY)
    rp.record_rate_limit(s)
    assert s.delay == rp.MAX_DELAY
