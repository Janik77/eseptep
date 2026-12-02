"""Dedicated local ESEPTEP easy review; no external calls or hosted database."""
import argparse
import json
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
DEFAULT_PORT = 8252
DEFAULT_DATA = ROOT / 'meeting-demo-data' / 'owner-journey'
INTERACTIVE_DATA = ROOT / 'meeting-demo-data' / 'interactive-apartment'


def configure(data):
    if data.is_symlink() or data.parent.is_symlink():
        raise SystemExit('Refusing a symlink demo directory.')
    data.mkdir(parents=True, exist_ok=True)
    paths = {name: data / name for name in ('guided.sqlite3', 'private', 'scenario.json')}
    if any(path.is_symlink() for path in paths.values()):
        raise SystemExit('Refusing a symlink demo file.')
    db = paths['guided.sqlite3']
    if db.exists() and not paths['scenario.json'].is_file():
        raise SystemExit('The database has no generated demo sentinel. Choose a fresh --data-dir.')
    os.environ.update(DJANGO_SETTINGS_MODULE='config.settings', DJANGO_ENV='development',
        DJANGO_DEBUG='true', DJANGO_ALLOWED_HOSTS='localhost,127.0.0.1',
        DJANGO_DB_PATH=str(db), DJANGO_PRIVATE_MEDIA_ROOT=str(paths['private']),
        ESEPTEP_DEMO_MODE='1', ESEPTEP_CLOSED_PILOT='0', ESEPTEP_GUIDED_DEMO='1',
        ESEPTEP_CONTRACT_DEMO_ENABLED='1', ESEPTEP_CONTRACT_AI_ENABLED='0',
        ESEPTEP_CONTRACT_OFFLINE_MOCK='0', PLAN_AI_ENABLED='0', ESTIMATE_AI_ENABLED='0',
        OPENAI_LIVE_CONFIRMED='0', OPENAI_API_KEY='', LOCAL_AI_BUDGET_PATH='')
    return paths


def seed(base, fresh, *, interactive=False):
    from datetime import date
    from django.contrib.auth.models import User
    from django.core.management import call_command
    from django.db import transaction
    from django.utils import timezone
    from accounts.models import UserProfile, ClientProject
    from calculators.models import MaterialPrice, PriceBook
    from calculators.material_keys import material_key
    from calculators.price_import import import_floor_prices
    from calculators.pricing import lock_price_configuration
    from core.management.commands.seed_meeting_demo import DEMO_PASSWORD, USERNAMES
    from repairs.models import PilotCity, Repair
    clients = (('demo-client@example.test', 'Учебная квартира A · 72 м²'),
               ('demo-client-b@example.test', 'Учебная квартира B · 72 м²'))
    if interactive:
        clients = tuple((email, name.replace('72', '40')) for email, name in clients)
    with transaction.atomic():
        if fresh:
            call_command('seed_meeting_demo', confirm_isolated=True, verbosity=0)
        if User.objects.exclude(username__in=(*USERNAMES, clients[1][0])).exists():
            raise SystemExit('Database contains a non-synthetic account. Choose a fresh --data-dir.')
        city, _ = PilotCity.objects.get_or_create(key='шымкент', defaults={'name':'Шымкент','enabled':True})
        for (username, title), customer in zip(clients, ('Айдар Учебный', 'Дана Учебная')):
            user, created = User.objects.get_or_create(username=username, defaults={'email':username})
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save(update_fields=['password'])
            if not user.get_full_name().strip():
                user.first_name, user.last_name = customer.split()
                user.save(update_fields=['first_name', 'last_name'])
            profile, _ = UserProfile.objects.get_or_create(user=user, defaults={'role':'client','city':'Шымкент'})
            if profile.role != 'client':
                raise SystemExit('Synthetic review account has an unexpected role.')
            project, _ = ClientProject.objects.get_or_create(user=user,title=title,defaults={'city':'Шымкент','area_m2':40 if interactive else 72,'rooms':2 if interactive else 5})
            Repair.objects.get_or_create(project=project, defaults={'city':city,'enabled':True})
        if fresh:
            lock_price_configuration()
            csv = 'material,unit,price_basis,pack_coverage,price_kzt\nlaminate,м²,pack,2.2,9900.00\n'
            book, _ = import_floor_prices(csv.encode(),store='Учебный прайс ESEPTEP',
                version='meeting-demo-guided-v1',source='Учебный прайс. Не предложение магазина.',
                date_text=date(2026,11,20).isoformat(),write=True)
            if interactive:
                spc = MaterialPrice(book=book, calculator_slug='laminat-spc-parket', variant_key='',
                    material_key=material_key('SPC покрытие', 'м²'), unit='м²',
                    price_basis='canonical', pack_coverage='2.2', price='6600.00')
                spc.full_clean()
                spc.save()
            PriceBook.objects.filter(is_active=True).update(is_active=False)
            book.is_active=True
            book.published_at=timezone.now()
            book.save(update_fields=['is_active','published_at'])
    return {'mode':'guided-synthetic','base':base,
            **{key:{'username':username,'password':DEMO_PASSWORD,'project':title}
               for key,(username,title) in zip(('first','second'), clients)}}


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--port', type=int, default=DEFAULT_PORT)
    cli.add_argument('--data-dir', type=Path)
    cli.add_argument('--interactive-apartment', action='store_true')
    cli.add_argument('--prepare-only', action='store_true')
    args = cli.parse_args()
    if not 1024 <= args.port <= 65535:
        cli.error('Choose a loopback port between 1024 and 65535.')
    if not args.prepare_only:
        with socket.socket() as sock:
            if sock.connect_ex((HOST,args.port)) == 0:
                raise SystemExit(f'Port {args.port} is already in use; no process was stopped.')
    os.chdir(ROOT)
    sys.path.insert(0,str(ROOT))
    data = args.data_dir or (INTERACTIVE_DATA if args.interactive_apartment else DEFAULT_DATA)
    sentinel = data / 'scenario.json'
    if not data.is_symlink() and not sentinel.is_symlink() and sentinel.is_file():
        previous = json.loads(sentinel.read_text(encoding='utf-8'))
        if bool(previous.get('interactive_apartment')) != args.interactive_apartment:
            raise SystemExit('This demo directory belongs to a different fixture. Choose a fresh --data-dir.')
    paths = configure(data.absolute())
    fresh = not paths['guided.sqlite3'].exists()
    import django
    django.setup()
    from django.core.management import call_command
    call_command('migrate',interactive=False,verbosity=0)
    base = f'http://{HOST}:{args.port}'
    scenario = seed(base, fresh, interactive=args.interactive_apartment)
    scenario['interactive_apartment'] = args.interactive_apartment
    paths['scenario.json'].write_text(json.dumps(scenario, ensure_ascii=False), encoding='utf-8')
    print(f'Учебный маршрут ESEPTEP, без OpenAI: {base}/', flush=True)
    print(f'Локальные учебные аккаунты: {paths["scenario.json"]}', flush=True)
    if not args.prepare_only:
        call_command('runserver',f'{HOST}:{args.port}',use_reloader=False)


if __name__ == '__main__':
    main()
