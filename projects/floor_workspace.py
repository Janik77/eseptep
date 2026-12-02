"""Verified geometry for one repository-owned demonstration PDF only."""
from hashlib import sha256
from django.conf import settings

DEMO_KEY = 'apartment-40'
DEMO_NAME = 'ESEPTEP_plan_demo_40m2.pdf'
DEMO_ROOMS = (
    dict(name='Гостиная', kind='other', area='20.00', page=1),
    dict(name='Прихожая', kind='other', area='6.00', page=1),
    dict(name='Спальня', kind='other', area='10.08', page=1),
    dict(name='Санузел', kind='bathroom', area='3.92', page=1),
)
# Insets are visual walls, not survey dimensions. Room order matches the source explication.
ROOM_SHAPES = (
    dict(x=2, y=3, w=49, h=90, label='01'),
    dict(x=52, y=3, w=15, h=90, label='02'),
    dict(x=68, y=3, w=30, h=55, label='03'),
    dict(x=68, y=60, w=30, h=33, label='04'),
)


def demo_source():
    return settings.BASE_DIR / 'repairs' / 'fixtures' / DEMO_NAME


def is_interactive_demo(upload, analysis):
    return bool(analysis and analysis.model == 'offline-fixture'
                and upload.comment == 'MEETING_SAMPLE:' + DEMO_KEY
                and upload.source_sha256 == sha256(demo_source().read_bytes()).hexdigest())
