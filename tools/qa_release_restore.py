"""Offline ESEPTEP release-candidate restore and migration rehearsal.

Inputs must already be a matched, authorized snapshot; this tool never edits
them and deliberately does not start a service or enable a paid provider.
"""
import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
IMPORTANT = (
    'auth_user', 'accounts_clientproject', 'projects_projectupload',
    'projects_wholeplanestimate', 'accounts_savedwholeestimate',
    'accounts_servicerequest', 'accounts_wholesupplieroffer',
    'repairs_repair', 'repairs_democontract', 'repairs_contractversion',
)


def counts(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as con:
        if con.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise SystemExit('SQLite integrity check failed')
        tables = {name for name, in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {name: con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in IMPORTANT if name in tables}


def documents(root):
    files = {}
    for directory, folders, names in os.walk(root, followlinks=False):
        for name in folders + names:
            path = Path(directory, name)
            if path.is_symlink():
                raise SystemExit('Refusing symlink inside the private media snapshot')
        for name in names:
            path = Path(directory, name)
            with path.open('rb') as stream:
                files[path.relative_to(root)] = hashlib.file_digest(stream, 'sha256').digest()
    return files


def rehearsal(source, media, parent):
    baseline = counts(source)
    if not {'auth_user', 'accounts_clientproject'} <= baseline.keys():
        raise SystemExit('Expected a migrated ESEPTEP source database, not an empty or unrelated file')
    private_files = documents(media)
    with tempfile.TemporaryDirectory(prefix='eseptep-release-', dir=parent) as target:
        work = Path(target)
        dest = work / 'snapshot.sqlite3'
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src, \
                closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
        if counts(dest) != baseline:
            raise SystemExit('Input DB changed during snapshot; obtain a consistent copy')
        restored = work / 'private'
        shutil.copytree(media, restored)
        if documents(restored) != private_files:
            raise SystemExit('Private media copy does not match input')
        env = os.environ.copy()
        env.update(
            DJANGO_ENV='production', DJANGO_DEBUG='false',
            DJANGO_ALLOWED_HOSTS='release-rehearsal.invalid',
            DJANGO_CSRF_TRUSTED_ORIGINS='https://release-rehearsal.invalid',
            DJANGO_SECRET_KEY='offline-only-restore-rehearsal-do-not-use-online-73fcb93ff-2026',
            DJANGO_DB_PATH=str(dest), DJANGO_PRIVATE_MEDIA_ROOT=str(restored),
            ESEPTEP_CLOSED_PILOT='1', ESEPTEP_DEMO_MODE='0',
            ESEPTEP_CONTRACT_DEMO_ENABLED='1', ESEPTEP_CONTRACT_AI_ENABLED='0',
            ESEPTEP_CONTRACT_OFFLINE_MOCK='0', ESEPTEP_GUIDED_DEMO='0',
            PLAN_AI_ENABLED='0', ESTIMATE_AI_ENABLED='0',
            OPENAI_LIVE_CONFIRMED='0', OPENAI_API_KEY='', LOCAL_AI_BUDGET_PATH='',
            DJANGO_TRUST_PROXY="true",
        )
        for args in (('check', '--deploy', '--fail-level', 'WARNING'),
                     ('migrate', '--plan'), ('migrate', '--noinput'), ('migrate', '--check')):
            subprocess.run([sys.executable, 'manage.py', *args], cwd=ROOT, env=env, check=True)
        after = counts(dest)
        delta = {name: (quantity, after.get(name)) for name, quantity in baseline.items()
                 if after.get(name) != quantity}
        if delta:
            raise SystemExit(f'Business row counts changed: {delta!r}')
        if documents(restored) != private_files:
            raise SystemExit('Private media changed during migration')
        if counts(source) != baseline or documents(media) != private_files:
            raise SystemExit('Input snapshot changed during rehearsal')
        print(f'Offline restore checked: {len(baseline)} tables, {len(private_files)} private files; paid AI disabled.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-db', type=Path, required=True)
    parser.add_argument('--snapshot-private-media', type=Path, required=True)
    parser.add_argument('--isolated-work-parent', type=Path, required=True)
    args = parser.parse_args()
    source, media, parent = args.snapshot_db, args.snapshot_private_media, args.isolated_work_parent
    if source.is_symlink() or not source.is_file() or media.is_symlink() or not media.is_dir():
        parser.error('Use a regular SQLite file and a real private media directory')
    if parent.is_symlink() or not parent.is_dir() or parent.resolve().is_relative_to(ROOT) or parent.resolve().is_relative_to(media.resolve()):
        parser.error('Work parent must be an existing isolated directory outside the checkout and inputs')
    rehearsal(source, media, parent)


if __name__ == '__main__':
    main()
