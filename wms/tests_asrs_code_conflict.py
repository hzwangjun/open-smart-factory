from wms.tests_asrs_rack_config import RackApplyTests, url_apply
from wms.models import Location


class RackCodeConflictTests(RackApplyTests):
    def test_other_library_code_blocks_apply_and_preserves_rows(self):
        loc=Location.objects.filter(library='stacker_a').first()
        loc.library='other_test';loc.save(update_fields=['library'])
        before=Location.objects.count()
        preview=self.client.post(url_apply(self.a.pk)+'?dry_run=1').json()['data']
        self.assertIn(loc.code,preview['blocked_codes'])
        response=self.client.post(url_apply(self.a.pk))
        self.assertEqual(response.status_code,409)
        self.assertEqual(Location.objects.count(),before)
        loc.refresh_from_db();self.assertEqual(loc.library,'other_test')

