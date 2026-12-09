import functools
import http.server
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nxnative/dm/android/tools"))
import fetch_game as F  # noqa: E402


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


class FetchGameTest(unittest.TestCase):
    def test_refuses_zip_slip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            z = make_zip(Path(td) / "a.zip", {"../evil.txt": "x"})
            with self.assertRaises(F.FetchError):
                F.extract([z], Path(td) / "out")
            self.assertFalse((Path(td) / "evil.txt").exists())

    def test_finds_the_one_game_folder(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            z = make_zip(root / "a.zip", {"SXSG/game.nsp": "n", "SXSG/update.nsp": "u", "SXSG/prod.keys": "k"})
            F.extract([z], root / "zip")
            self.assertEqual(F.find_game_folder(root / "zip"), root / "zip" / "SXSG")

    def test_refuses_no_game_and_two_games(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            F.extract([make_zip(root / "a.zip", {"readme.txt": "x"})], root / "none")
            with self.assertRaises(F.FetchError):
                F.find_game_folder(root / "none")
            F.extract([make_zip(root / "b.zip", {"A/x.nsp": "1", "B/y.xci": "2"})], root / "two")
            with self.assertRaisesRegex(F.FetchError, "2 folders"):
                F.find_game_folder(root / "two")

    def test_main_direct_link_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            serve = Path(td) / "serve"
            serve.mkdir()
            make_zip(serve / "game.zip", {"Dump/game.nsp": "nsp-bytes", "Dump/prod.keys": "keys-bytes"})
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve))
            handler.log_message = lambda *a, **k: None
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                work = Path(td) / "work"
                url = f"http://127.0.0.1:{httpd.server_address[1]}/game.zip"
                zips = F.fetch_zip(url, work)
                F.extract(zips, work / "zip")
                game = F.find_game_folder(work / "zip")
                self.assertEqual(sorted(p.name for p in game.iterdir()), ["game.nsp", "prod.keys"])
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_main_rejects_plain_http_and_bad_gofile_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SystemExit):
                F.main(["--url", "http://example.invalid/g.zip", "--work", td + "/w"])
            self.assertIsNone(F.GOFILE_SHARE.match("https://gofile.io/d/abc/extra"))
            self.assertIsNotNone(F.GOFILE_SHARE.match("https://gofile.io/d/AbC123"))


if __name__ == "__main__":
    unittest.main()
