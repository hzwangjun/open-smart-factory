import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import check_token_refs as guard


class SourceBoundaryTests(unittest.TestCase):
    def test_generated_release_ignored_and_source_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for directory in (root / "static/css", root / "static/antd/release", root / "static/js", root / "frontend/src"):
                directory.mkdir(parents=True)
            (root / "static/css/base.css").write_text(":root {\n --known: red;\n}\n", encoding="utf-8")
            (root / "static/antd/release/bundle.css").write_text("a { color: var(--generated-only, red); }", encoding="utf-8")
            source = root / "frontend/src/page.css"
            source.write_text("a { color: var(--live-missing, red); }", encoding="utf-8")
            with patch.object(guard, "ROOT", str(root)), patch.object(guard, "CSS_DIR", str(root / "static")):
                self.assertIn("--live-missing", guard.scan()[2])
                self.assertNotIn("--generated-only", guard.scan()[2])
                (root / "static/js/host.js").write_text("element.style.setProperty(\"--live-missing\", \"1px\");", encoding="utf-8")
                self.assertNotIn("--live-missing", guard.scan()[2])
                (root / "static/js/host.js").write_text("", encoding="utf-8")
                self.assertIn("--live-missing", guard.scan()[2])


if __name__ == "__main__":
    unittest.main()
