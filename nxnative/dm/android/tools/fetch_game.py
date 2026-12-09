#!/usr/bin/env python3
"""Fetch the player's game zip for the full APK build (.github/workflows/android-apk.yml).

The zip holds a folder with the game (an NSP or XCI, and optionally its update and DLC), and may hold prod.keys. The source is either a
direct https link to the zip or a gofile.io share link (https://gofile.io/d/<id>). Everything is written under --work:

    <work>/download.zip   the zip as downloaded (deleted after extraction)
    <work>/zip/           the zip's contents
    <work>/game/          the folder that holds the NSP / XCI (moved here: a stable path for porter)
    <work>/prod.keys      the prod.keys found in the zip, when there is one

The URL is never printed. Zip entries that would land outside the folder are refused.
"""
import argparse
import json
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

GAME_EXTENSIONS = ('.nsp', '.xci', '.nsz', '.xcz')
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


def fetch_zip(url, work):
    """Download the zip (or the gofile share's single zip, or its zip parts) into work; returns the zip paths."""
    work.mkdir(parents=True, exist_ok=True)
    g = GOFILE_SHARE.match(url)
    if g:
        files = gofile_files(g.group(1))
        zips = [(name, link, token) for name, link, token in files if name.lower().endswith('.zip')]
        if not zips:
            raise FetchError('gofile: the share holds no .zip file')
        out = []
        for i, (name, link, token) in enumerate(zips):
            dest = work / f'download-{i}.zip'
            print(f'downloading {Path(name).name} from gofile')
            download(link, dest, cookie=f'accountToken={token}')
            out.append(dest)
        return out
    name = Path(urllib.parse.urlparse(url).path).name or 'game.zip'
    dest = work / 'download.zip'
    print(f'downloading {name}')
    download(url, dest)
    return [dest]


def extract(zips, dest):
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    for z in zips:
        if not zipfile.is_zipfile(z):
            raise FetchError(f'{z.name} is not a zip file')
        with zipfile.ZipFile(z) as archive:
            for info in archive.infolist():
                target = (dest / info.filename).resolve()
                if target != root and root not in target.parents:
                    raise FetchError(f'refusing a zip entry outside the folder: {info.filename!r}')
            archive.extractall(dest)
        z.unlink()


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
    a = ap.parse_args(argv)
    if not a.url.startswith('https://'):
        raise SystemExit('the link must start with https://')
    work = a.work
    if work.exists():
        shutil.rmtree(work)
    try:
        zips = fetch_zip(a.url, work)
        zip_root = work / 'zip'
        extract(zips, zip_root)
        game = find_game_folder(zip_root)
        keys = sorted(p for p in zip_root.rglob('*') if p.is_file() and p.name.lower() == 'prod.keys')
        if keys:
            shutil.copyfile(keys[0], work / 'prod.keys')
            print('prod.keys found in the zip')
        shutil.move(str(game), str(work / 'game'))
        print(f"game folder: {len(list((work / 'game').iterdir()))} entries")
    except (FetchError, OSError, urllib.error.URLError, zipfile.BadZipFile, KeyError) as e:
        print(f'[RED] {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
