"""Contract, rolling validation and failure behavior for WCS motion forecasts."""
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from wcs import motion_forecast as motion


def trace(fn=lambda t: (t, 2 * t, -2 * t), times=range(10)):
    start = datetime(2025, 5, 1, tzinfo=timezone.utc)
    result = []
    for t in times:
        x, y, z = fn(t)
        result.append(dict(ts=(start + timedelta(seconds=t)).isoformat(), x=x, y=y, z=z))
    return result


class MotionForecastTests(unittest.TestCase):
    def test_contract_fields_and_version(self):
        path = Path(__file__).resolve().parents[1] / 'docs' / 'motion_forecast.md'
        doc = path.read_text(encoding='utf-8')
        self.assertTrue(doc.splitlines()[0].endswith('v' + motion.VERSION), '请同步预测契约版本')
        root, point = doc.split("### 仿真位置")
        keys = lambda section: re.findall(r"^\| `(\w+)` \|", section, re.M)
        ok, failure = motion.predict(trace()), motion.predict([])
        self.assertEqual(sorted(ok), sorted(keys(root)))
        self.assertEqual(sorted(failure), sorted(keys(root)))
        self.assertEqual(sorted(ok['points'][0]), sorted(keys(point)))

    def test_constant_velocity_irregular_clock(self):
        times = [0, .9, 1.5, 2.8, 3.4, 5]
        points = trace(times=times)
        points[1]['ts'] = '2025-05-01T08:00:00.900+08:00'
        got = motion.predict(points, horizon=10)
        self.assertTrue(got['available'])
        self.assertEqual(got['motion'], '匀速')
        self.assertEqual(got['speed_mps'], 3)
        self.assertEqual(got['origin_ts'], points[-1]['ts'])
        self.assertEqual(got['horizon_s'], 10)
        self.assertEqual(got['validation_samples'], 2)
        self.assertEqual(got['validation_mae_m'], 0)
        self.assertEqual([p['dt'] for p in got['points']], list(range(1, 11)))
        self.assertEqual(got['points'][-1], dict(dt=10, x=15, y=30, z=-30))

    def test_stationary_and_slow_sampling(self):
        got = motion.predict(trace(lambda t: (3, 4, 9)))
        self.assertTrue(got['available'])
        self.assertEqual(got['motion'], '静止')
        self.assertEqual(got['speed_mps'], 0)
        self.assertEqual(got['points'][4], dict(dt=5, x=3, y=4, z=9))
        slow = motion.predict(trace(lambda t: (.1 * t, 0, 0), [i / 10 for i in range(10)]))
        self.assertEqual(slow['motion'], '匀速')
        self.assertEqual(slow['speed_mps'], .1)

    def test_acceleration_fitted_from_observations(self):
        points = trace(lambda t: (2 + .25 * t ** 2, 4 - t, 0))
        got = motion.predict(points)
        self.assertEqual(got['motion'], '匀加速')
        self.assertEqual(got['validation_samples'], 6)
        self.assertEqual(got['validation_mae_m'], 0)
        self.assertEqual(got['points'][-1], dict(dt=5, x=51, y=-10, z=0))

    def test_last_observation_is_held_out(self):
        # Only the last single-step forecast misses, by 6 cm. Including the
        # held-out observation in its own velocity fit would lower this value.
        points = trace()
        points[-1]['x'] += .06
        got = motion.predict(points)
        self.assertEqual(got['motion'], '匀速')
        self.assertEqual(got['validation_mae_m'], .01)
        self.assertEqual(got['validation_samples'], 6)

    def assert_rejected(self, points, horizon=5):
        got = motion.predict(points, horizon)
        self.assertFalse(got['available'])
        self.assertIsNone(got['validation_mae_m'])
        self.assertIsNone(got['speed_mps'])
        self.assertEqual(got['points'], [])
        self.assertRegex(got['reason'], '[一-龥]')
        self.assertNotRegex(got['reason'], '[A-Za-z_]')
        json.dumps(got, allow_nan=False)

    def test_braking_does_not_cross_stop_or_exceed_speed_limit(self):
        braking = trace(lambda t: (6 * t - .25 * t ** 2, 0, 0))
        got = motion.predict(braking, 2)
        self.assertEqual(got['motion'], '匀减速')
        self.assertEqual(got['speed_mps'], 1.5)
        self.assert_rejected(braking, 4)
        self.assert_rejected(trace(lambda t: (t * t, 0, 0)), 5)
        self.assert_rejected(trace(lambda t: (9990 + t, 0, 0)), 2)

    def test_jumps_and_gaps_restart_the_window(self):
        for times in ([0, 1, 2, 3, 4, 10], [0, 1, 2, 3, 4, 80]):
            self.assert_rejected(trace(times=times))
        points = trace()
        points[-1]['x'] += 100
        self.assert_rejected(points)
        self.assert_rejected(trace(lambda t: (t if t < 9 else 7, 0, 2)))
        restarted = motion.predict(trace(times=[0, 1, 2, 3, 4, 80, 81, 82, 83, 84, 85]))
        self.assertTrue(restarted['available'])
        self.assertEqual(restarted['validation_samples'], 2)

    def test_invalid_data_and_short_histories(self):
        for h in [0, 11, True, 2.0, None]:
            self.assert_rejected(trace(), h)
        for entries in [None, [], trace(times=range(5)), trace(times=[1, 2, 3, 4, 5, 5]),
                        trace(times=[1, 2, 3, 4, 5, 3])]:
            self.assert_rejected(entries)
        for value in [float('nan'), float('inf'), 10001, 10 ** 400, None, True, '3']:
            points = trace()
            points[-1]['x'] = value
            self.assert_rejected(points)
        for stamp in ['invalid', '2024-01-01T00:00:00', None, 1]:
            points = trace()
            points[1]['ts'] = stamp
            self.assert_rejected(points)

    def test_inputs_immutable_and_work_window_bounded(self):
        points = trace(times=range(1000))
        points[0]['x'] = None
        saved = [row.copy() for row in points]
        got = motion.predict(points)
        self.assertTrue(got['available'])
        self.assertEqual(got, motion.predict(points[-32:]))
        self.assertEqual(points, saved)
