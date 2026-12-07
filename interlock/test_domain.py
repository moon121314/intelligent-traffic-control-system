from datetime import UTC, datetime, timedelta
from unittest import TestCase

from .domain import Phase, SignalEngine, SignalState, Stage


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


class SignalEngineTests(TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.engine = SignalEngine(self.clock)
        self.green = SignalState(Stage.GREEN, Phase.NORTH_SOUTH)

    def assert_signals(self, state, north_south, east_west):
        self.assertEqual(
            state.signals, {Phase.NORTH_SOUTH: north_south, Phase.EAST_WEST: east_west}
        )

    def test_change_requires_full_yellow_and_all_red_in_either_direction(self):
        for source, target in (
            (Phase.NORTH_SOUTH, Phase.EAST_WEST),
            (Phase.EAST_WEST, Phase.NORTH_SOUTH),
        ):
            with self.subTest(source=source):
                green = SignalState(Stage.GREEN, source)
                yellow = self.engine.request_green(green, target)
                self.assertEqual(yellow.signals, {source: "YELLOW", target: "RED"})
                self.clock.now += timedelta(seconds=5, microseconds=-1)
                self.assertEqual(self.engine.advance(yellow), yellow)
                self.clock.now += timedelta(microseconds=1)
                all_red = self.engine.advance(yellow)
                self.assert_signals(all_red, "RED", "RED")
                self.clock.now += timedelta(seconds=2, microseconds=-1)
                self.assertEqual(self.engine.advance(all_red), all_red)
                self.clock.now += timedelta(microseconds=1)
                next_green = self.engine.advance(all_red)
                self.assertEqual(next_green.signals, {source: "RED", target: "GREEN"})

    def test_late_poll_does_not_skip_all_red(self):
        yellow = self.engine.request_green(self.green, Phase.EAST_WEST)
        self.clock.now += timedelta(seconds=20)
        all_red = self.engine.advance(yellow)
        self.assert_signals(all_red, "RED", "RED")
        self.assertEqual(all_red.deadline, self.clock.now + timedelta(seconds=2))
        self.assertEqual(self.engine.advance(all_red), all_red)

    def test_startup_waits_in_all_red_before_first_green(self):
        idle = SignalState()
        self.assert_signals(idle, "RED", "RED")
        self.assertEqual(self.engine.advance(idle), idle)
        waiting = self.engine.request_green(idle, Phase.NORTH_SOUTH)
        self.assert_signals(waiting, "RED", "RED")
        self.assertEqual(self.engine.advance(waiting), waiting)
        self.clock.now += timedelta(seconds=2)
        self.assertEqual(self.engine.advance(waiting), self.green)

    def test_repeated_and_conflicting_requests_preserve_pending_transition(self):
        self.assertEqual(self.engine.request_green(self.green, Phase.NORTH_SOUTH), self.green)
        yellow = self.engine.request_green(self.green, Phase.EAST_WEST)
        self.assertEqual(self.engine.request_green(yellow, Phase.EAST_WEST), yellow)
        with self.assertRaises(ValueError):
            self.engine.request_green(yellow, Phase.NORTH_SOUTH)

    def test_invalid_state_cannot_assign_an_active_phase_in_all_red(self):
        with self.assertRaises(ValueError):
            SignalState(Stage.ALL_RED, Phase.NORTH_SOUTH)

    def test_invalid_green_cannot_include_a_pending_phase(self):
        with self.assertRaises(ValueError):
            SignalState(Stage.GREEN, Phase.NORTH_SOUTH, Phase.EAST_WEST)
