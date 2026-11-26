from io import BytesIO
from openpyxl import load_workbook
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from common.tests import make_user
from wms.models import AsrsRackConfig

class RackExcelTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user('excel_rack_admin', superuser=True))
        self.rack = AsrsRackConfig.objects.get(library='stacker_a')
        self.base = f'/api/v1/wms/asrs/racks/{self.rack.pk}/'

    def workbook(self):
        response = self.client.get(self.base + 'excel-template/')
        self.assertEqual(response.status_code, 200)
        return load_workbook(BytesIO(response.content))

    def upload(self, workbook):
        data = BytesIO(); workbook.save(data)
        return self.client.post(self.base + 'excel-preview/', {'file': SimpleUploadedFile('rack.xlsx', data.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})

    def test_preview_does_not_write_and_validates_parameters(self):
        book = self.workbook(); book.active.cell(2, 2).value = self.rack.cols + 1
        response = self.upload(book)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['data']['fields']['cols'], self.rack.cols + 1)
        original = self.rack.cols; self.rack.refresh_from_db(); self.assertEqual(self.rack.cols, original)
        book.active.cell(2, 3).value = 3
        self.assertEqual(self.upload(book).status_code, 400)

    def test_rejects_different_library_and_formula(self):
        book = self.workbook(); book.active.cell(2, 1).value = 'stacker_b'
        self.assertEqual(self.upload(book).status_code, 400)
        book.active.cell(2, 1).value = 'stacker_a'; book.active.cell(2, 2).value = '=2+2'
        self.assertEqual(self.upload(book).status_code, 400)

    def test_rejects_user_without_permission(self):
        book = self.workbook(); self.client.force_login(make_user('excel_rack_reader', role='只读访客'))
        self.assertEqual(self.upload(book).status_code, 403)

    def test_contract_matches_columns_and_routes(self):
        from pathlib import Path
        from django.conf import settings
        from django.urls import resolve
        from wms.rack_views import _EXCEL_COLUMNS
        contract = (Path(settings.BASE_DIR) / 'docs' / 'asrs_excel.md').read_text(encoding='utf-8')
        for label, key in _EXCEL_COLUMNS:
            self.assertTrue(label in contract, f'Excel 契约缺少表头：{label}')
            self.assertTrue(key == 'library' or key in contract, f'Excel 契约缺少字段：{key}')
        for suffix in ('excel-template/', 'excel-preview/'):
            self.assertTrue(suffix in contract, f'Excel 契约缺少端点：{suffix}')
            self.assertIsNotNone(resolve(self.base + suffix))
