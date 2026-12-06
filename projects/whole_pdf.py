"""PDF from saved immutable snapshot; no reprice or external requests."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from django.utils.translation import get_language


def build_pdf(estimate):
    font = Path(__file__).resolve().parent.parent / 'calculators/pdf_fonts/DejaVuSans.ttf'
    if 'WholePlan' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('WholePlan', str(font)))
    style = ParagraphStyle('body', fontName='WholePlan', fontSize=10, leading=15, spaceAfter=8)
    kk = (get_language() or '').startswith('kk')
    def tr(ru, kz): return kz if kk else ru
    def p(text): return Paragraph(escape(str(text)), style)
    s = estimate.snapshot
    multi = s.get("scope") == "room-finishes-v1"
    items = [p('ESEPTEP · '+(tr('Смета материалов отделки', 'Әрлеу материалдарының сметасы') if multi else tr('Смета материалов пола', 'Еден материалдарының сметасы'))),
             p(f"#{estimate.pk} · {s['version']} · {estimate.created_at.isoformat()}"),
             p(tr('Предварительная смета материалов. Работа мастера не включена.', 'Материалдардың алдын ала сметасы. Жұмыс құны кірмейді.') if multi else tr('Предварительно. Работы, стены и потолки не включены. Неизвестные цены не равны нулю.',
                  'Алдын ала. Жұмыс, қабырға және төбе кірмейді. Белгісіз баға нөл емес.')),
             p(tr('Источник цен: ', 'Баға көзі: ')+str(s.get('price_source') or tr('не указан','көрсетілмеген')))]
    if s.get('price_version'):
        items.append(p(tr('Редакция каталога сметы ESEPTEP: ', 'ESEPTEP сметасының каталог нұсқасы: ') + s['price_version']))
    priced = sum(r.get('line_total') is not None for r in s['procurement'])
    calculated = sum(bool(r.get('known')) for r in s['rooms'])
    items.append(p(tr(f'Рассчитано комнат: {calculated} из {len(s["rooms"])}. Цены: по {priced} из {len(s["procurement"])} позиций.',
                      f'Есептелген бөлмелер: {calculated} / {len(s["rooms"])}. Бағалар: {priced} / {len(s["procurement"])} позиция.')))
    if multi:
        for room in s['scope_result']['rooms']:
            g = room['geometry']
            labels = (tr('Пол', 'Еден'), tr('Стены', 'Қабырға'), tr('Потолок', 'Төбе'))
            vals = (g.get('floor_m2'), g.get('wall_m2'), g.get('ceiling_m2'))
            items.append(p(room['name'] + ': ' + ' / '.join(f'{label} {value if value is not None else "?"} м²' for label, value in zip(labels, vals))))
        for issue in s['scope_result']['issues']:
            items.append(p(issue.get('room_name', '') + ' · ' + (issue.get('message_kk' if kk else 'message_ru') or issue.get('code', ''))))
    for room in ([] if multi else s['rooms']):
        items.append(p(f"{room['name']} · {room['area'] or '?'} м² · {room['finish']}"))
        items.append(p(str(room.get('visual_evidence') or room.get('evidence') or '')))
    items.append(Spacer(1, 12))
    for row in s['procurement']:
        price = row['unit_price'] if row['unit_price'] is not None else tr('уточнить цену','бағаны нақтылау')
        total = row['line_total'] if row['line_total'] is not None else '?'
        quantity = row['quantity'] + ' ' + row['unit']
        if row.get('purchase_unit') == 'pack':
            pack = tr('упак.', 'қапт.')
            quantity = f"{row['purchase_quantity']} {pack} ({row['pack_coverage']} {row['unit']} / {pack}; {tr('нужно', 'қажет')} {quantity})"
            if row.get('purchase_covered_quantity'):
                quantity += f"; {tr('к закупке', 'сатып алу')} {row['purchase_covered_quantity']} {row['unit']}"
        items.append(p(f"{row['title']}: {quantity} × {price} = {total} ₸"))
    for category in s.get('scope_categories', []):
        items.append(p(category['room_name'] + ' · ' + category['title_kk' if kk else 'title']))
        if category['stale']:
            items.append(p(tr('Размеры изменились. Нужен перерасчёт.', 'Өлшемдер өзгерді. Қайта есептеу қажет.')))
        else:
            items.append(p(tr('Предварительно, без цены.', 'Алдын ала, бағасыз.')))
            for line in category['report']['materials']:
                items.append(p(f"{line['title']}: {line['quantity']} {line['unit']}"))
    subtotal = s['priced_subtotal'] + ' ₸' if priced or not multi else tr('требуется ответ магазина', 'дүкеннің жауабы қажет')
    items.extend([p(tr('Подытог позиций с ценой: ', 'Бағасы бар позициялар жиыны: ')+subtotal),
                  p(tr('Окончательная стоимость неизвестна. Согласуйте работы и недостающие данные.',
                       'Соңғы құны белгісіз. Жұмысты және жетіспейтін деректерді келісіңіз.'))])
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, rightMargin=42, leftMargin=42).build(items)
    return output.getvalue()
