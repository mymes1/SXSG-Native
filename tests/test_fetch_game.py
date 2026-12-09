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


    KEYS = "".join(f"key_{i} = {i:032x}\n" for i in range(12)).encode()

    def _serve(self, td, files):
        serve = Path(td) / "serve"
        serve.mkdir(exist_ok=True)
        for name, data in files.items():
            (serve / name).write_bytes(data)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve))
        handler.log_message = lambda *a, **k: None
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def test_recognises_prod_keys(self) -> None:
        self.assertTrue(F.looks_like_prod_keys(self.KEYS))
        self.assertTrue(F.looks_like_prod_keys(b"# comment\n" + self.KEYS))
        self.assertFalse(F.looks_like_prod_keys(b"hello world\n"))
        self.assertFalse(F.looks_like_prod_keys(b"\xff\xfe\x00binary"))

    def test_fetch_keys_direct_link_and_rejects_other_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = self._serve(td, {"prod.keys": self.KEYS, "notkeys.txt": b"just text\n"})
            dest = Path(td) / "out" / "prod.keys"
            dest.parent.mkdir()
            F.fetch_keys(base + "/prod.keys", dest)
            self.assertEqual(dest.read_bytes(), self.KEYS)
            with self.assertRaisesRegex(F.FetchError, "not a prod.keys"):
                F.fetch_keys(base + "/notkeys.txt", Path(td) / "out" / "x.keys")
            self.assertFalse((Path(td) / "out" / "x.keys").exists())

    def test_main_keys_link_wins_over_zip_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = self._serve(td, {"game.zip": b"", "link.keys": self.KEYS})
            serve = Path(td) / "serve"
            make_zip(serve / "game.zip", {"Dump/game.nsp": "n", "Dump/prod.keys": "zip-keys"})
            work = Path(td) / "work"
            rc = F.run(base + "/game.zip", work, base + "/link.keys")
            self.assertEqual(rc, 0)
            self.assertEqual((work / "prod.keys").read_bytes(), self.KEYS)
            self.assertEqual(sorted(p.name for p in (work / "game").iterdir()), ["game.nsp"])

    def test_main_rejects_plain_http_keys_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(SystemExit):
                F.main(["--url", "https://example.invalid/g.zip", "--work", td + "/w", "--keys-url", "http://example.invalid/k"])


    def test_detects_archive_kind_by_contents(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            z = make_zip(Path(td) / "named.rar", {"a.nsp": "x"})   # a zip called .rar is still a zip
            self.assertEqual(F.archive_kind(z), "zip")
            r = Path(td) / "game.zip"
            r.write_bytes(F.RAR_MAGIC + b"\x00" * 16)            # a rar called .zip is still a rar
            self.assertEqual(F.archive_kind(r), "rar")
            junk = Path(td) / "junk.bin"
            junk.write_bytes(b"hello")
            self.assertIsNone(F.archive_kind(junk))

    def _fake_7zz(self, td, exit_code=0):
        """A stand-in for 7zz: `x -y ... -oDIR -- ARCHIVE` unzips the archive's body (the test rar is a zip after its magic)."""
        bindir = Path(td) / "bin"
        bindir.mkdir(exist_ok=True)
        script = bindir / "7zz"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, zipfile, io\n"
            "args = sys.argv[1:]\n"
            "out = [a[2:] for a in args if a.startswith('-o')][0]\n"
            "src = args[-1]\n"
            f"if {exit_code}: print('boom', file=sys.stderr); sys.exit({exit_code})\n"
            "data = open(src, 'rb').read()[6:]\n"
            "zipfile.ZipFile(io.BytesIO(data)).extractall(out)\n"
        )
        script.chmod(0o755)
        return bindir

    def test_extracts_rar_with_seven_zip(self) -> None:
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            bindir = self._fake_7zz(td)
            body = Path(td) / "body.zip"
            make_zip(body, {"Dump/game.nsp": "n", "Dump/prod.keys": "k"})
            rar = Path(td) / "download-0.rar"
            rar.write_bytes(F.RAR_MAGIC + body.read_bytes())
            out = Path(td) / "zip"
            with mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}):
                F.extract([rar], out)
            self.assertEqual(F.find_game_folder(out), out / "Dump")
            self.assertFalse(rar.exists())

    def test_rar_needs_seven_zip_and_reports_failures(self) -> None:
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            rar = Path(td) / "x.rar"
            rar.write_bytes(F.RAR_MAGIC + b"\x00" * 16)
            with mock.patch.dict(os.environ, {"PATH": td + "/nothing-here"}):
                with self.assertRaisesRegex(F.FetchError, "needs 7-Zip"):
                    F.extract([rar], Path(td) / "o1")
            bindir = self._fake_7zz(td, exit_code=2)
            with mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}):
                with self.assertRaisesRegex(F.FetchError, "exit 2"):
                    F.extract([rar], Path(td) / "o2")

    def test_main_direct_rar_link(self) -> None:
        import os
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            bindir = self._fake_7zz(td)
            body = Path(td) / "body.zip"
            make_zip(body, {"Game/game.xci": "x"})
            serve = Path(td) / "serve"
            serve.mkdir()
            (serve / "game.rar").write_bytes(F.RAR_MAGIC + body.read_bytes())
            base = self._serve_dir(serve)
            work = Path(td) / "work"
            with mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}):
                self.assertEqual(F.run(base + "/game.rar", work), 0)
            self.assertEqual([p.name for p in (work / "game").iterdir()], ["game.xci"])

    def _serve_dir(self, serve):
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve))
        handler.log_message = lambda *a, **k: None
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_address[1]}"


if __name__ == "__main__":
    unittest.main()
