"""Multi-room estimate: exact geometry, two stages (demand then purchase).

Rules are dimension-based pilot rules, not manufacturers' specifications.
Published owner prices and package coverage are separate from pilot defaults.
"""
from collections import OrderedDict
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP

D = Decimal
RULE_VERSION = 'multiroom-1'
LIMIT = D('100000')
RULES = {
    'laminate': ('floor', 'floor_cover', 'Ламинат', 'Ламинат', 'm2', 'pack', '2.2', '10', 'laminat-spc-parket', 'mat_0067'),
    'spc': ('floor', 'floor_cover', 'SPC', 'SPC', 'm2', 'pack', None, '10', 'laminat-spc-parket', 'mat_0002'),
    'floor_tile': ('floor', 'floor_cover', 'Напольная плитка', 'Еден тақташасы', 'm2', 'pack', None, '10', 'plitka-keramogranit', 'mat_0091'),
    'wall_paint': ('walls', 'paint', 'Краска для стен', 'Қабырға бояуы', 'l', 'l', '1', '0', 'malyarka', 'mat_0066'),
    'wall_tile': ('walls', 'wall_tile', 'Настенная плитка', 'Қабырға тақташасы', 'm2', 'pack', None, '10', 'plitka-keramogranit', 'mat_0091'),
    'ceiling_pvc': ('ceiling', 'ceiling', 'Полотно натяжного потолка', 'Керме төбе кенебі', 'm2', 'm2', '1', '0', 'natyazhnoy-potolok', 'mat_0084'),
}
MESSAGES = {
    'missing_floor_area': ('Подтвердите площадь пола или обе стороны.', 'Еденнің ауданын немесе екі қабырғасын растаңыз.'),
    'missing_perimeter': ('Укажите периметр помещения.', 'Бөлменің периметрін көрсетіңіз.'),
    'missing_height': ('Укажите высоту стен.', 'Қабырға биіктігін көрсетіңіз.'),
    'invalid_openings': ('Проверьте размеры и число проёмов.', 'Ойықтардың өлшемі мен санын тексеріңіз.'),
    'openings_exceed_wall_area': ('Площадь проёмов не меньше площади стен. Проверьте размеры.', 'Ойықтардың ауданы қабырға ауданынан кем емес. Өлшемдерді тексеріңіз.'),
    'invalid_dimensions': ('Проверьте введённый размер.', 'Енгізілген өлшемді тексеріңіз.'),
    'unknown_material': ('Выберите материал для этой поверхности.', 'Бұл бетке арналған материалды таңдаңыз.'),
    'invalid_reserve': ('Укажите запас от 0 до 100%.', 'Қорды 0–100% аралығында көрсетіңіз.'),
    'missing_package': ('Уточните размер упаковки.', 'Қаптама көлемін нақтылаңыз.'),
    'missing_price': ('Цена не подтверждена. Уточните у магазина.', 'Баға расталмаған. Дүкеннен нақтылаңыз.'),
    'missing_wall_tile_area': ('Укажите чистую площадь участка под плитку или выберите все стены.', 'Тақташа төселетін таза ауданды көрсетіңіз немесе барлық қабырғаны таңдаңыз.'),
    'invalid_rule': ('Нужно проверить норму расхода материала.', 'Материалдың шығын нормасын тексеру қажет.'),
}


def _decimal(value, *, zero=False, maximum=LIMIT, positive_floor=D('0.000001')):
    try:
        if isinstance(value, bool):
            return None
        number = D(str(value).strip().replace(',', '.'))
        if not number.is_finite() or number > maximum:
            return None
        return number if number >= positive_floor or (zero and number == 0) else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _display(value):
    if value is None:
        return None
    raw = format(value, 'f')
    return raw.rstrip('0').rstrip('.') if '.' in raw else raw


def _money(value):
    return None if value is None else format(value.quantize(D('.01'), rounding=ROUND_HALF_UP), 'f')


def get_catalog(*, include_published=True):
    """Read the published catalog; lack of a catalog never produces fake prices."""
    catalog = {}
    for sku, (category, kind, ru, kk, unit, sale, pack, reserve, slug, key) in RULES.items():
        catalog[sku] = {
            'sku': sku, 'category': category, 'kind': kind, 'label': ru, 'label_ru': ru, 'label_kk': kk,
            'need_unit': unit, 'sale_unit': sale, 'package_size': pack, 'unit_price': None,
            'reserve_percent': reserve, 'layers': '2' if kind == 'paint' else '1',
            'coverage_per_unit': '10' if kind == 'paint' else '1',
            'source': None, 'rule_version': RULE_VERSION, 'rule_source': 'pilot_dimensional',
            'catalog_key': key, 'calculator_slug': slug, 'package_source': 'pilot' if pack and sale == 'pack' else None,
        }
    if not include_published:
        return catalog
    from django.apps import apps
    if not apps.ready:
        return catalog
    from django.db import OperationalError, ProgrammingError
    from calculators.models import MaterialPrice, RecipeCalculator

    try:
        prices = list(MaterialPrice.objects.filter(
            book__is_active=True, book__published_at__isnull=False,
            material_key__in={rule[-1] for rule in RULES.values()},
        ).select_related('book'))
    except (OperationalError, ProgrammingError):
        # Estimate still exposes canonical need where the price tables cannot be read.
        return catalog
    try:
        recipes = {entry.slug: entry.current for entry in RecipeCalculator.objects.select_related('current').filter(
            slug__in={item['calculator_slug'] for item in catalog.values()},
            current__isnull=False,
        )}
    except (OperationalError, ProgrammingError):
        recipes = {}
    for item in catalog.values():
        variant = '' if item['calculator_slug'] == 'laminat-spc-parket' else 'comfort'
        edition = recipes.get(item['calculator_slug'])
        if edition:
            rule = edition.rules.get(f"{variant}:{item['catalog_key']}", {})
            _apply_published_rule(item, edition.pk, rule)
        unit = {'m2': 'м²', 'l': 'л'}[item['need_unit']]
        matching = [
            p for p in prices if p.calculator_slug == item['calculator_slug']
            and p.material_key == item['catalog_key'] and p.unit == unit
            and p.variant_key == variant
        ]
        p = matching[0] if matching else None
        if p is None:
            continue
        psize = _decimal(p.pack_coverage)
        if psize is not None:
            item.update(package_size=_display(psize), sale_unit='pack', package_source='published')
        if item['sale_unit'] == 'pack' and psize is None:
            # A canonical price doesn't attest the pilot package (or any SKU's package).
            # Show need/quantity without multiplying a market price by an assumed package.
            continue
        if p.price_basis == 'pack':
            price = p.price if psize else None
        elif item['sale_unit'] == 'pack':
            price = (p.price * psize).quantize(D('.01'), rounding=ROUND_HALF_UP)
        else:
            price = p.price
        if price:
            item['unit_price'] = _display(price)
            item['source'] = {
                'store': p.book.store_name, 'version': p.book.version,
                'date': p.book.price_date.isoformat(), 'note': p.book.source_note,
            }
    return catalog


def _apply_published_rule(item, version, rule):
    """Reuse compatible admin rules without applying legacy per-room rounding.

    The published area/coverage rate already encodes the complete operation,
    so paint layers aren't multiplied a second time. For an unsupported mode,
    fail closed rather than silently replacing the owner's rule with a default.
    """
    if rule.get('disabled') or rule.get('when') or rule.get('replacement'):
        item.update(rule_invalid=True, rule_version=f'{RULE_VERSION}:recipe-{version}',
                    rule_source='published_recipe')
        return
    mode = rule.get('mode')
    if not mode:
        return
    rate = _decimal(rule.get('rate'))
    reserve = _decimal(rule.get('reserve', '0') or '0', zero=True, maximum=D(100))
    if reserve is None or (mode != 'legacy' and rate is None):
        item['rule_invalid'] = True
    elif mode == 'area':
        item.update(layers='1', coverage_per_unit='1', unit_multiplier=_display(rate))
    elif mode == 'coverage':
        item.update(layers='1', coverage_per_unit=_display(rate))
    elif mode == 'factor':
        item['unit_multiplier'] = _display(rate)
    elif mode != 'legacy':
        item['rule_invalid'] = True
    if reserve is not None:
        item['reserve_percent'] = _display(reserve)
    item.update(rule_version=f'{RULE_VERSION}:recipe-{version}', rule_source='published_recipe')


def _issue(code, room, category=None, field=None):
    ru, kk = MESSAGES[code]
    return {'code': code, 'category': category, 'room_id': room['id'], 'room_name': room['name'],
            'field': field, 'message_ru': ru, 'message_kk': kk}


def _geometry(raw, room, default_height):
    issues = room['issues']

    def reading(key, *, zero=False):
        value = raw.get(key)
        result = _decimal(value, zero=zero)
        if result is None and value not in ('', None):
            issues.append(_issue('invalid_dimensions', room, field=key))
        return result

    length, width = reading('length_m'), reading('width_m')
    measured_area = reading('area_m2')
    manual_perimeter = reading('perimeter_m')
    rect = length is not None and width is not None and raw.get('shape') not in ('measured', 'irregular')
    floor = length * width if rect else measured_area
    perimeter = manual_perimeter if manual_perimeter is not None else (2 * (length + width) if rect else None)
    height = reading('height_m')
    if raw.get('height_m') in ('', None):
        height = _decimal(default_height)

    if raw.get('openings_m2') not in ('', None):
        openings = reading('openings_m2', zero=True)
    else:
        openings = D(0)
        for opening in raw.get('openings') or ():
            if not isinstance(opening, dict):
                openings = None
                break
            w = _decimal(opening.get('width_m'))
            h = _decimal(opening.get('height_m'))
            count = _decimal(opening.get('count', 1), maximum=D(1000))
            if w is None or h is None or count is None or count != count.to_integral_value():
                openings = None
                break
            openings += w * h * count
    if openings is None:
        issues.append(_issue('invalid_openings', room, 'walls', 'openings'))
    walls = None
    if perimeter is not None and height is not None and openings is not None:
        walls = perimeter * height - openings
        if walls <= 0:
            walls = None
            issues.append(_issue('openings_exceed_wall_area', room, 'walls', 'openings'))
    return {'floor_m2': floor, 'wall_m2': walls, 'ceiling_m2': floor, 'perimeter_m': perimeter,
            'height_m': height, 'openings_m2': openings}


def _purchase_line(contributions):
    first = contributions[0]
    need = sum((D(row['need']) for row in contributions), D(0))
    package = _decimal(first['package_size'])
    price = _decimal(first['unit_price'], maximum=D('1000000000'))
    quantity = None
    if first['sale_unit'] == 'pack':
        if package is not None:
            quantity = (need / package).to_integral_value(rounding=ROUND_CEILING)
    else:
        quantity = need
    total = None
    if price is not None and quantity is not None:
        total = _money(price * quantity)
    return {**first, 'room_id': None, 'room_name': None, 'category': first['category'],
            'categories': list(dict.fromkeys(row['category'] for row in contributions)),
            'work_area_m2': _display(sum((D(row['work_area_m2']) for row in contributions), D(0))),
            'need': _display(need), 'quantity': _display(quantity), 'total': total,
            'contributions': contributions}


def calculate_estimate(rooms, *, default_height=None, catalog=None):
    """Compute from confirmed inputs; callers keep OCR suggestions outside this API.

    Quote lines combine identical materials within one delivery group before pack rounding.
    Unpriced rows preserve quantities and can't masquerade as zero-tenge rows.
    """
    catalog = get_catalog() if catalog is None else catalog
    rows, issues, groups = [], [], OrderedDict()
    for index, raw in enumerate(rooms, 1):
        room = {'id': str(raw.get('id') or index), 'name': str(raw.get('name') or index),
                'geometry': {}, 'lines': [], 'issues': []}
        geometry = _geometry(raw if raw.get('geometry_confirmed', True) else {}, room, default_height)
        room['geometry'] = {key: _display(value) for key, value in geometry.items()}
        for category, selected in (raw.get('works') or {}).items():
            selected = {'sku': selected} if isinstance(selected, str) else selected
            if not selected or not isinstance(selected, dict) or not selected.get('sku'):
                continue
            sku = selected['sku']
            item = catalog.get(sku)
            if not item or item['category'] != category:
                room['issues'].append(_issue('unknown_material', room, category, 'sku'))
                continue
            kind = item['kind']
            area_key = {'floor': 'floor_m2', 'walls': 'wall_m2', 'ceiling': 'ceiling_m2'}[category]
            area = geometry[area_key]
            if kind == 'wall_tile':
                if selected.get('area_m2') not in ('', None):
                    area = _decimal(selected['area_m2'])
                    if area is None or (geometry['wall_m2'] is not None and area > geometry['wall_m2']):
                        room['issues'].append(_issue('invalid_dimensions', room, category, 'area_m2'))
                        continue
                elif selected.get('scope') in ('partial', 'zone'):
                    room['issues'].append(_issue('missing_wall_tile_area', room, category, 'area_m2'))
                    continue
            if area is None:
                if category == 'walls':
                    for key, code in [('perimeter_m', 'missing_perimeter'), ('height_m', 'missing_height')]:
                        if geometry[key] is None:
                            room['issues'].append(_issue(code, room, category, key))
                else:
                    room['issues'].append(_issue('missing_floor_area', room, category, 'area_m2'))
                continue
            reserve = _decimal(selected.get('reserve_percent', item.get('reserve_percent', '0')),
                               zero=True, maximum=D(100))
            if reserve is None:
                room['issues'].append(_issue('invalid_reserve', room, category, 'reserve_percent'))
                continue
            layers = _decimal(item.get('layers', '1'), maximum=D(20))
            coverage = _decimal(item.get('coverage_per_unit', '1'))
            multiplier = _decimal(item.get('unit_multiplier', '1'))
            if item.get('rule_invalid') or layers is None or coverage is None or multiplier is None:
                room['issues'].append(_issue('invalid_rule', room, category))
                continue
            reserved_area = area * (1 + reserve / 100)
            need = reserved_area * layers * multiplier / coverage
            package_size = _display(_decimal(item.get('package_size')))
            unit_price = _display(_decimal(item.get('unit_price'), maximum=D('1000000000')))
            if item['sale_unit'] == 'pack' and package_size is None:
                room['issues'].append(_issue('missing_package', room, category, 'package_size'))
            if unit_price is None:
                room['issues'].append(_issue('missing_price', room, category, 'unit_price'))
            line = {
                'room_id': room['id'], 'room_name': room['name'], 'category': category, 'sku': sku,
                'label': item['label'], 'label_ru': item.get('label_ru', item['label']),
                'label_kk': item.get('label_kk', item['label']), 'need': _display(need),
                'need_unit': item['need_unit'], 'sale_unit': item['sale_unit'], 'package_size': package_size,
                'quantity': None, 'unit_price': unit_price, 'total': None, 'work_area_m2': _display(area),
                'reserve_percent': _display(reserve), 'reserved_area_m2': _display(reserved_area),
                'layers': _display(layers), 'coverage_per_unit': _display(coverage), 'unit_multiplier': _display(multiplier),
                'delivery_group': str(selected.get('delivery_group') or 'default'),
                'source': item.get('source'), 'package_source': item.get('package_source'),
                'rule_source': item.get('rule_source'), 'rule_version': item.get('rule_version', RULE_VERSION),
            }
            room['lines'].append(line)
            # Explicit catalog material identity can combine wall/floor applications of the
            # same tile. Without an identity, two UI choices are different materials.
            key = (item.get('shared_sku') or sku, line['delivery_group'], line['need_unit'],
                   line['sale_unit'], package_size, unit_price)
            groups.setdefault(key, []).append(line)
        rows.append(room)
        issues.extend(room['issues'])
    purchase = [_purchase_line(group) for group in groups.values()]
    priced = [D(line['total']) for line in purchase if line['total'] is not None]
    return {'rooms': rows, 'purchase': purchase, 'issues': issues,
            'known_total': _money(sum(priced)) if priced else None,
            'unpriced_count': len(purchase) - len(priced), 'rule_version': RULE_VERSION}
