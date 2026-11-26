from unittest.mock import patch
from django.test import TestCase
from django.contrib.auth import get_user_model
from .worker_autostart import worker_lock, worker_running


class WorkerAutostartTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('worker_test', 'worker@example.com', 'test')
        self.client.force_login(self.user)

    def test_endpoint_checks_and_starts_worker(self):
        with patch('twin.worker_autostart.ensure_worker') as start:
            response = self.client.post('/api/v1/twin/editor/worker/ensure/', {}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ready'])
        start.assert_called_once()

    def test_start_failure_is_actionable(self):
        with patch('twin.worker_autostart.ensure_worker', side_effect=RuntimeError('unavailable')):
            response = self.client.post('/api/v1/twin/editor/worker/ensure/', {}, content_type='application/json')
        self.assertEqual(response.status_code, 503)
        self.assertIn('启动失败', response.json()['detail'])

    def test_anonymous_cannot_start(self):
        self.client.logout()
        with patch('twin.worker_autostart.ensure_worker') as start:
            response = self.client.post('/api/v1/twin/editor/worker/ensure/', {}, content_type='application/json')
        self.assertIn(response.status_code, (401, 403))
        start.assert_not_called()

    def test_running_lock_excludes_second_holder(self):
        with worker_lock('running') as acquired:
            self.assertTrue(acquired)
            self.assertTrue(worker_running())
        self.assertFalse(worker_running())

    def test_web_restart_recovers_queued_jobs(self):
        from .worker_autostart import recover_pending
        with patch('twin.models.TwinLightweightJob.objects.filter') as queued, patch('twin.worker_autostart.ensure_worker') as start:
            queued.return_value.exists.return_value = True
            recover_pending()
        start.assert_called_once()

    def test_web_restart_does_not_start_without_jobs(self):
        from .worker_autostart import recover_pending
        with patch('twin.models.TwinLightweightJob.objects.filter') as conversions, patch('twin.models.TwinGenerationJob.objects.filter') as generations, patch('twin.worker_autostart.ensure_worker') as start:
            conversions.return_value.exists.return_value = False
            generations.return_value.exists.return_value = False
            recover_pending()
        start.assert_not_called()
