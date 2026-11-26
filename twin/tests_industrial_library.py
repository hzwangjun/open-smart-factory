import hashlib
import json
import struct
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from twin.glb_inspect import inspect_glb


class IndustrialLibraryFilesTests(SimpleTestCase):
    def test_bundled_models_are_licensed_verified_and_self_contained(self):
        root=Path(settings.BASE_DIR)/'twin_library'
        manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(len(manifest['models']),49)
        self.assertEqual(len({m['id'] for m in manifest['models']}),49)
        for pack in manifest['packs']:
            self.assertIn('CC0',(root/pack['license_file']).read_text(encoding='utf-8-sig'))
            self.assertTrue(pack['url'].startswith('https://kenney.nl/assets/'))
        for model in manifest['models']:
            with self.subTest(model=model['id']):
                path=(root/model['file']).resolve();self.assertTrue(path.is_relative_to(root.resolve()))
                raw=path.read_bytes();self.assertEqual(hashlib.sha256(raw).hexdigest(),model['sha256'])
                self.assertTrue(inspect_glb(raw)['ok']);self.assertEqual(model['license'],'CC0-1.0')
                document=json.loads(raw[20:20+struct.unpack_from('<I',raw,12)[0]])
                self.assertFalse(any(i.get('uri') for i in document.get('images',[])))
                self.assertFalse(any(i.get('uri') for i in document.get('buffers',[])))
