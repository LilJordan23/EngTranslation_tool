from app.harness.timing import StageTimings


def test_stage_timing_uses_independent_monotonic_intervals():
    ticks = iter([10.0, 12.0, 15.5, 16.0])
    timing = StageTimings(clock=lambda: next(ticks))
    timing.start("extract")
    timing.start("translate")
    timing.start("audit")
    assert timing.finish() == {"extract": 2.0, "translate": 3.5, "audit": 0.5}
