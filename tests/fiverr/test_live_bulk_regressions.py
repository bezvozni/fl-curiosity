from pathlib import Path
import tempfile
import unittest
from fl_curiosity.fiverr.contracts import read_json, write_json
from fl_curiosity.fiverr.internals.gig import _parse_gig
from fl_curiosity.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES


class LiveBulkRegressions(unittest.TestCase):
    def test_atomic_json_temp_name_fits_windows_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / ("g" * (245 - len(str(root)) - 1 - 5) + ".json")
            write_json(target, {"ok": True})
            self.assertEqual(read_json(target), {"ok": True})
            self.assertEqual(list(root.glob(".tmp-*")), [])

    def test_pdf_page_array_from_actual_download_is_saved_as_links(self):
        raw = read_json(BASE / "pdf-gig.json")
        parsed = _parse_gig(raw)
        links = [r for r in parsed["tables"]["media_links"] if r["source_path"] == "media.pages[0]"]
        self.assertEqual(len(links), 1)
        self.assertIn("_Creative Portfolio _f6kfxv.jpg", links[0]["url"])
        self.assertTrue(
            any(r["row_id"] == links[0]["media_row_id"] for r in parsed["tables"]["media"])
        )


if __name__ == "__main__":
    unittest.main()
