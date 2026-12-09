#!/usr/bin/env python3
"""Fetch the player's game zip for the full APK build (.github/workflows/android-apk.yml).

The archive (a .zip or a .rar, found by its contents) holds a folder with the game (an NSP or XCI, and optionally its update and DLC), and may hold prod.keys. The source is either a
direct https link to the zip or a gofile.io share link (https://gofile.io/d/<id>). Everything is written under --work:

    <work>/download-*.zip the archive(s) as downloaded (deleted after extraction)
    <work>/zip/           the archive's contents
    <work>/game/          the folder that holds the NSP / XCI (moved here: a stable path for porter)
    <work>/prod.keys      the prod.keys: the one at --keys-url when given, else the one in the zip

The URL is never printed. Zip entries that would land outside the folder are refused.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

# RAR is read with 7-Zip (7zz from the 7zip package, which reads RAR5; 7z / 7za also work). The CI job installs it.
SEVEN_ZIP_NAMES = ('7zz', '7z', '7za')
ZIP_MAGIC = b'PK\x03\x04'
RAR_MAGIC = b'Rar!\x1a\x07'   # RAR 4 and RAR 5 both start with it

GAME_EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz')
ARCHIVE_EXTENSIONS = ('.zip', '.rar')
KEYS_MAX_BYTES = 1 << 20
# a prod.keys line: "name = hex" (the 0x prefix is optional); a real file has dozens of them
KEY_LINE = re.compile(r'^\s*[A-Za-z0-9_]+\s*=\s*(0x)?[0-9A-Fa-f]+\s*$')
USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) sxsg-ci-fetch'
GOFILE_SHARE = re.compile(r'^https://gofile\.io/d/([A-Za-z0-9]+)/?$')


class FetchError(Exception):
    pass


def _request(url, headers=None, method='GET', data=None):
    h = {'User-Agent': USER_AGENT}
    h.update(headers or {})
    return urllib.request.Request(url, headers=h, method=method, data=data)


def _json(req):
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def download(url, dest, cookie=None):
    """Stream url to dest. Any http(s) URL works (the CLI only lets https through)."""
    headers = {'Cookie': cookie} if cookie else None
    with urllib.request.urlopen(_request(url, headers), timeout=120) as r, open(dest, 'wb') as f:
        shutil.copyfileobj(r, f, length=1 << 20)
    return dest


def gofile_files(share_id):
    """[(path inside the share, download link)] for every file in a gofile share, folders walked.

    gofile's public web client makes these calls: a guest account token, the website token its script carries (wt), then the folder's contents.
    """
    account = _json(_request('https://api.gofile.io/accounts', method='POST', data=b''))
    if account.get('status') != 'ok':
        raise FetchError(f"gofile: could not open a guest account ({account.get('status')})")
    token = account['data']['token']
    with urllib.request.urlopen(_request('https://gofile.io/dist/js/global.js'), timeout=120) as r:
        script = r.read().decode('utf-8', 'replace')
    m = re.search(r'\bwt\s*[:=]\s*["\']([^"\']+)["\']', script)
    if not m:
        raise FetchError('gofile: the website token was not found in its script (gofile changed its site)')
    wt = m.group(1)
    files = []

    def walk(content_id, prefix):
        q = urllib.parse.urlencode({'wt': wt, 'cache': 'true'})
        data = _json(_request(f'https://api.gofile.io/contents/{content_id}?{q}',
                              headers={'Authorization': f'Bearer {token}'}))
        if data.get('status') != 'ok':
            raise FetchError(f"gofile: the share could not be read ({data.get('status')}); is it public and not password-protected?")
        node = data['data']
        for child in (node.get('children') or {}).values():
            if child.get('type') == 'folder':
                walk(child['id'], prefix + child['name'] + '/')
            else:
                files.append((prefix + child['name'], child['link'], token))

    walk(share_id, '')
    return files


def archive_kind(path):
    """'zip', 'rar' or None, from the file's first bytes (its name is not trusted)."""
    with open(path, 'rb') as f:
        head = f.read(8)
    if head.startswith(ZIP_MAGIC):
        return 'zip'
    if head.startswith(RAR_MAGIC):
        return 'rar'
    return None


def seven_zip():
    for name in SEVEN_ZIP_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def looks_like_prod_keys(data):
    """True when data reads as a prod.keys file: at least a handful of "name = hex" lines. Its contents are never printed."""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
    return sum(1 for ln in lines if KEY_LINE.match(ln)) >= 8


def fetch_keys(url, dest):
    """Download prod.keys from a direct link or a gofile share (the share's prod.keys, or its only file), check it, write it to dest."""
    g = GOFILE_SHARE.match(url)
    if g:
        files = gofile_files(g.group(1))
        named = [f for f in files if Path(f[0]).name.lower() == 'prod.keys']
        if len(named) == 1:
            name, link, token = named[0]
        elif not named and len(files) == 1:
            name, link, token = files[0]
        else:
            raise FetchError('gofile: the share needs exactly one prod.keys file (or a single file)')
        cookie = f'accountToken={token}'
    else:
        name, link, cookie = Path(urllib.parse.urlparse(url).path).name or 'prod.keys', url, None
    tmp = dest.with_suffix('.download')
    print(f'downloading the keys file {Path(name).name}')
    download(link, tmp, cookie=cookie)
    if tmp.stat().st_size > KEYS_MAX_BYTES:
        tmp.unlink()
        raise FetchError('the keys file is larger than 1 MB: it is not a prod.keys')
    if not looks_like_prod_keys(tmp.read_bytes()):
        tmp.unlink()
        raise FetchError('the file is not a prod.keys (no "name = hex" key lines)')
    tmp.replace(dest)
    print('prod.keys fetched from the link')


def fetch_zip(url, work):
    """Download the zip (or the gofile share's single zip, or its zip parts) into work; returns the zip paths."""
    work.mkdir(parents=True, exist_ok=True)
    g = GOFILE_SHARE.match(url)
    if g:
        files = gofile_files(g.group(1))
        archives = [(name, link, token) for name, link, token in files if name.lower().endswith(ARCHIVE_EXTENSIONS)]
        if not archives:
            raise FetchError('gofile: the share holds no .zip or .rar file')
        out = []
        for i, (name, link, token) in enumerate(archives):
            dest = work / f'download-{i}{Path(name).suffix.lower()}'
            print(f'downloading {Path(name).name} from gofile')
            download(link, dest, cookie=f'accountToken={token}')
            out.append(dest)
        return out
    name = Path(urllib.parse.urlparse(url).path).name or 'game.zip'
    dest = work / ('download' + (Path(name).suffix.lower() if name.lower().endswith(ARCHIVE_EXTENSIONS) else '.zip'))
    print(f'downloading {name}')
    download(url, dest)
    return [dest]


def extract(archives, dest):
    """Extract every archive (zip or rar) into dest, then check that nothing ended up outside it."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    for a in archives:
        kind = archive_kind(a)
        if kind == 'zip':
            with zipfile.ZipFile(a) as archive:
                for info in archive.infolist():
                    target = (dest / info.filename).resolve()
                    if target != root and root not in target.parents:
                        raise FetchError(f'refusing a zip entry outside the folder: {info.filename!r}')
                archive.extractall(dest)
        elif kind == 'rar':
            tool = seven_zip()
            if not tool:
                raise FetchError('a .rar needs 7-Zip (7zz, 7z or 7za) to be extracted; the CI job installs the 7zip package')
            # -y: yes to all; -snld: no symlinks are made; -aoa: overwrite; the archive is read, never run
            r = subprocess.run([tool, 'x', '-y', '-snld', '-aoa', f'-o{dest}', '--', str(a)],
                               capture_output=True, text=True, errors='replace')
            if r.returncode != 0:
                raise FetchError(f'7-Zip could not extract the .rar (exit {r.returncode}): {r.stderr.strip()[-300:]}')
        else:
            raise FetchError(f'{a.name} is neither a zip nor a rar file')
        a.unlink()
    for p in root.rglob('*'):   # a rar may hold links or paths that leave the folder: refuse them
        if p.is_symlink() or (root not in p.resolve().parents and p.resolve() != root):
            raise FetchError(f'refusing an entry outside the folder: {p.relative_to(root)}')


def find_game_folder(zip_root):
    """The one folder that holds an NSP / XCI (its update and DLC sit beside it)."""
    folders = sorted({p.parent for p in zip_root.rglob('*') if p.is_file() and p.suffix.lower() in GAME_EXTENSIONS})
    if not folders:
        raise FetchError('the zip holds no .nsp, .xci, .nsz or .xcz file')
    if len(folders) > 1:
        names = ', '.join(str(f.relative_to(zip_root)) for f in folders)
        raise FetchError(f'the zip holds {len(folders)} folders with a game ({names}): keep one game per zip')
    return folders[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description='Download the game zip, extract it and find the game folder and prod.keys.')
    ap.add_argument('--url', required=True, help='a direct https link to the zip, or a gofile.io/d/<id> share link')
    ap.add_argument('--work', type=Path, required=True)
    ap.add_argument('--keys-url', default='', help='optional: a direct https link or gofile share to a prod.keys file (it wins over the one in the zip)')
    a = ap.parse_args(argv)
    if not a.url.startswith('https://'):
        raise SystemExit('the link must start with https://')
    if a.keys_url and not a.keys_url.startswith('https://'):
        raise SystemExit('the keys link must start with https://')
    return run(a.url, a.work, a.keys_url)


def run(url, work, keys_url=''):
    if work.exists():
        shutil.rmtree(work)
    try:
        zips = fetch_zip(url, work)
        zip_root = work / 'zip'
        extract(zips, zip_root)
        game = find_game_folder(zip_root)
        keys = sorted(p for p in zip_root.rglob('*') if p.is_file() and p.name.lower() == 'prod.keys')
        if keys:
            shutil.copyfile(keys[0], work / 'prod.keys')
            print('prod.keys found in the zip')
        for k in keys:   # the keys are kept beside the game folder, not in it: porter gets them with -k
            if game in k.parents:
                k.unlink()
        shutil.move(str(game), str(work / 'game'))
        if keys_url:
            fetch_keys(keys_url, work / 'prod.keys')
        print(f"game folder: {len(list((work / 'game').iterdir()))} entries")
    except (FetchError, OSError, urllib.error.URLError, zipfile.BadZipFile, KeyError, ValueError, subprocess.SubprocessError) as e:
        print(f'[RED] {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
