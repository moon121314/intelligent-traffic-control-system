from datetime import UTC, datetime

from django.test import TestCase

from .domain import Phase, SignalEngine, SignalState, Stage
from .models import Junction, JunctionRuntime


class JunctionRuntimeTests(TestCase):
    def test_transition_and_mode_survive_database_round_trip(self):
        junction = Junction.objects.create(name="Junction B")
        runtime = JunctionRuntime.objects.create(
            junction=junction, mode=JunctionRuntime.Mode.MANUAL
        )
        self.assertEqual(runtime.signal_state(), SignalState())

        engine = SignalEngine(clock=lambda: datetime(2026, 1, 1, tzinfo=UTC))
        green = SignalState(Stage.GREEN, Phase.NORTH_SOUTH)
        transition = engine.request_green(green, Phase.EAST_WEST)
        runtime.set_signal_state(transition)
        runtime.save()

        reloaded = Junction.objects.get(pk=junction.pk).runtime
        self.assertEqual(reloaded.mode, JunctionRuntime.Mode.MANUAL)
        self.assertEqual(reloaded.signal_state(), transition)
