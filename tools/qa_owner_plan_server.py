"""Disposable loopback-only own-file browser fixture; never calls a provider."""
import argparse
import json
import os
import socket
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'tools')]
from run_contract_demo import configure, seed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--port', type=int, default=8252)
    parser.add_argument('--failure', action='store_true')
    args = parser.parse_args()
    target = args.directory
    tmp = Path(os.environ.get('TMPDIR', '/tmp')).resolve()
    if target.parent.resolve() != tmp or target.is_symlink() or not target.is_dir() or any(target.iterdir()):
        raise SystemExit('Use a newly created empty directory directly under TMPDIR.')
    if not 1024 <= args.port <= 65535:
        raise SystemExit('Use an unprivileged port.')
    with socket.socket() as sock:
        if sock.connect_ex(('127.0.0.1', args.port)) == 0:
            raise SystemExit('Port already in use; its application remains untouched.')
    os.environ.update(ESEPTEP_CLOSED_PILOT='0', ESEPTEP_GUIDED_DEMO='0', DJANGO_SECURE_SSL_REDIRECT='0')
    configure(target, fixture=True)
    if args.failure:
        from unittest.mock import patch
        calls = target / 'fixture-provider.json'
        calls.write_text('[]', encoding='utf-8')

        class SimulatedFailure:
            def __init__(self, **kwargs):
                from django.conf import settings
                assert settings.ESEPTEP_DEMO_MODE and settings.OPENAI_API_KEY == 'mock-only'
                self.responses = self

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def create(self, **kwargs):
                op = kwargs['text']['format']['name']
                counts = json.loads(calls.read_text(encoding='utf-8'))
                counts.append(op)
                calls.write_text(json.dumps(counts), encoding='utf-8')
                raise TimeoutError('Synthetic provider timeout')

        patch('core.openai_client.OpenAI', SimulatedFailure).start()
    else:
        from contract_fixture_provider import mock_provider
        mock_provider(target)
    import django
    from django.core.management import call_command
    django.setup()
    call_command('migrate', interactive=False, verbosity=0)
    seed()
    base = f'http://127.0.0.1:{args.port}'
    (target / 'scenario.json').write_text(json.dumps({
        'mode': 'mock-failure' if args.failure else 'mock-success',
        'base': base,
        'username': 'demo-client@example.test',
        'password': 'Demo-Meeting-2026!',
    }), encoding='utf-8')
    print(f'Own-file browser QA · synthetic only · {base}', flush=True)
    call_command('runserver', f'127.0.0.1:{args.port}', use_reloader=False)


if __name__ == '__main__':
    main()
