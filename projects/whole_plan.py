"""Whole-apartment floor estimate using existing calculators and published prices.
No AI call on recalculation, no wall-area inference, no assumed market prices.
"""
import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP
import re
from django.db import transaction
from calculators.definitions import CALCULATORS_BY_SLUG
from calculators.services import calculate_materials
from calculators.models import PriceBook
from calculators.material_keys import material_key
from calculators.pricing import quotation, lock_price_configuration
from .models import WholePlanEstimate
from .plan_analysis import area, PARSER_VERSION

FINISHES = ('tile', 'laminate', 'spc', 'parquet')
FLOOR_PRIMARY = {'laminate': 'Ламинат', 'spc': 'SPC покрытие',
                 'parquet': 'Паркет / инженерная доска', 'tile': 'Плитка комфорт'}


def purchase_option(value, *, reserve):
    value = str(value).strip().replace(',', '.')
    if not value:
        return None
    if not re.fullmatch(r'\d{1,3}(?:\.\d{1,4})?', value, flags=re.ASCII):
        raise ValueError('purchase_option')
    number = Decimal(value)
    if (reserve and not 0 <= number <= 35) or (not reserve and not Decimal('.01') <= number <= 100):
        raise ValueError('purchase_option')
    return format(number.normalize(), 'f')


def exact_text(value):
    return format(Decimal(value).normalize(), 'f')


def decimal_text(value):
    return str(Decimal(str(value)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def initial_rooms(analysis):
    rows = []
    for index, room in enumerate(analysis.rooms):
        explicit = room.get('finish') in FINISHES and bool(room.get('finish_evidence'))
        wet = room.get('kind') == 'bathroom'
        rows.append({**room, 'index': index, 'area': area(room.get('area')),
                     'finish': room['finish'] if explicit else ('tile' if wet else 'laminate'),
                     'finish_proposed': not explicit})
    return rows


def calculate_snapshot(rooms, analysis_id, purchase_options=None):
    purchase_options = purchase_options or {}
    book = PriceBook.objects.filter(is_active=True, published_at__isnull=False).first()
    output, grouped, procurement = [], {}, []
    recipe_versions = {}
    package_examples = []
    for original in rooms:
        row = {k: original.get(k) for k in ('index','name','area','source','page','evidence','visual_evidence','finish','finish_proposed','finish_evidence','finish_source')}
        if original.get('schedule_floor_page'):
            row.update(schedule_floor_page=original['schedule_floor_page'], line=original['line'])
        row['finish_source'] = row.get('finish_source') or ('suggested' if row['finish_proposed'] else 'plan' if row.get('finish_evidence') else 'user')
        row['area'] = area(row['area'])
        row['known'] = row['area'] is not None and Decimal(row['area']) >= 1
        row.update(materials=[], subtotal=None)
        output.append(row)
        if row['known']:
            grouped.setdefault(row['finish'], []).append(row)
    for finish, members in grouped.items():
        total_area = sum(Decimal(r['area']) for r in members)
        slug = 'plitka-keramogranit' if finish == 'tile' else 'laminat-spc-parket'
        definition = CALCULATORS_BY_SLUG[slug]
        inputs = {f['name']: str(f.get('default', '')) for f in definition['fields']}
        inputs['area'] = str(total_area)
        if finish == 'tile':
            inputs.update(zone='floor', tile_format='60x60', selected_variant='comfort')
        else:
            inputs['covering_type'] = finish
        result = calculate_materials(definition, inputs)
        if result.get('recipe_snapshot'):
            recipe_versions[slug] = result['recipe_snapshot']['version']
        # Sum canonical requirements before applying any pack ceiling. Other
        # finish/spec groups deliberately remain distinct, even for equal labels.
        requirements = {}
        for material in result['materials']:
            key = material['title'], material['unit']
            if key not in requirements:
                requirements[key] = dict(material)
            else:
                requirements[key]['quantity'] = str(
                    Decimal(str(requirements[key]['quantity'])) + Decimal(str(material['quantity'])))
        variant = 'comfort' if finish == 'tile' else ''
        primary = (FLOOR_PRIMARY[finish], 'м²')
        options = purchase_options.get(finish, {})
        editable_reserve = finish != 'tile' and requirements.get(primary, {}).get('configured_rule') is None
        reserve = Decimal(options.get('reserve_percent', '5')) if editable_reserve else None
        reserve_area = total_area * reserve / 100 if reserve is not None else None
        reserved_area = total_area + reserve_area if reserve_area is not None else None
        if 'reserve_percent' in options and primary in requirements and editable_reserve:
            requirements[primary]['quantity'] = exact_text(reserved_area)
        materials = list(requirements.values())
        overrides = {primary: Decimal(options['pack_coverage'])} if 'pack_coverage' in options else None
        quote = quotation(slug, variant, materials, book, include_packs=True, pack_overrides=overrides)
        priced = {(r['material_title'], r['unit_label']): r for r in (*quote['missing'], *quote['rows'])} if quote else {}
        group_rows = []
        for material in materials:
            if Decimal(str(material['quantity'])) <= 0:
                continue
            price = priced.get((material['title'], material['unit']))
            item = {'title': material['title'], 'unit': material['unit'],
                    'quantity': str(material['quantity']), 'unit_price': price.get('unit_price') if price else None,
                    'line_total': price.get('line_total') if price else None, 'finish': finish,
                    'material_key': material_key(material['title'], material['unit']),
                    'calculator_slug': slug, 'variant': 'comfort' if finish == 'tile' else '',
                    'specification': '60x60' if finish == 'tile' else finish}
            if price and price.get('price_basis') == 'pack':
                item.update({key: price[key] for key in ('price_basis', 'pack_coverage', 'purchase_quantity', 'purchase_unit', 'purchase_covered_quantity', 'catalog_unit_price') if key in price})
            if (material['title'], material['unit']) == primary:
                item['purchase_settings'] = {
                    'reserve_editable': editable_reserve,
                    'reserve_percent': options.get('reserve_percent', ''),
                    'effective_reserve_percent': exact_text(reserve) if reserve is not None else '',
                    'pack_coverage': options.get('pack_coverage', ''),
                    'effective_pack_coverage': item.get('pack_coverage', ''),
                }
                if item.get('purchase_unit') == 'pack':
                    calc = {
                        'title': item['title'], 'area': exact_text(total_area),
                        'room_count': len(members),
                        'reserve_percent': exact_text(reserve) if reserve is not None else None,
                        'reserve_area': exact_text(reserve_area) if reserve_area is not None else None,
                        'area_with_reserve': exact_text(reserved_area) if reserved_area is not None else None,
                        **{key: item[key] for key in ('quantity', 'pack_coverage', 'purchase_quantity',
                                                      'purchase_covered_quantity', 'unit_price', 'line_total')},
                    }
                    item['package_calculation'] = calc
                    # Compatibility for existing acceptance artifacts and saved PDFs;
                    # current UI explains each dynamic line in its actual purchase list.
                    if finish == "laminate" and item["line_total"] is not None and reserved_area is not None:
                        package_examples.append(calc)
            group_rows.append(item)
            procurement.append(item)
        # Room rows are transparent proportional allocations of the grouped kit.
        # Purchase rounding happens once per finish, never once per room.
        for member in members:
            ratio = Decimal(member['area']) / total_area
            member['materials'] = [
                {**{k: v for k, v in r.items() if k not in ('purchase_quantity', 'purchase_unit', 'pack_coverage', 'price_basis', 'catalog_unit_price', 'purchase_covered_quantity', 'package_calculation', 'purchase_settings')},
                 'unit_price': None if r.get('price_basis') == 'pack' else r['unit_price'],
                 'quantity': str((Decimal(r['quantity']) * ratio).quantize(Decimal('.0001'))),
                 'line_total': decimal_text(Decimal(r['line_total']) * ratio) if r['line_total'] is not None else None}
                for r in group_rows
            ]
            member['subtotal'] = decimal_text(sum(Decimal(r['line_total']) for r in member['materials'] if r['line_total'] is not None))
            member['allocation'] = 'area-share-of-grouped-kit'
    combined = {}
    for row in procurement:
        # Only identical supported specifications can share a procurement line.
        # Unknown registry entries never merge merely because their labels match.
        key = (row['material_key'], row['calculator_slug'], row['variant'],
               row['specification'], row['unit'], row['unit_price']) if row['material_key'] else ('unregistered', len(combined))
        if key not in combined:
            combined[key] = {**row}
        else:
            combined[key]['quantity'] = str(Decimal(combined[key]['quantity']) + Decimal(row['quantity']))
            if row['line_total'] is not None:
                combined[key]['line_total'] = decimal_text(Decimal(combined[key]['line_total']) + Decimal(row['line_total']))
    procurement = list(combined.values())
    subtotal = decimal_text(sum(Decimal(r['line_total']) for r in procurement if r['line_total'] is not None))
    complete = bool(procurement) and all(r['unit_price'] is not None for r in procurement)
    unknown = sum(not r['known'] for r in output)
    return {'version': PARSER_VERSION, 'analysis_id': analysis_id, 'rooms': output, 'procurement': procurement,
            **({'recipe_versions': recipe_versions} if recipe_versions else {}),
            **({'purchase_options': purchase_options} if purchase_options else {}),
            **({'package_example': package_examples[0]} if package_examples else {}),
            'known_area': decimal_text(sum(Decimal(r['area']) for r in output if r['known'])),
            'unknown_rooms': unknown, 'calculated_rooms': len(output) - unknown,
            'priced_positions': sum(r['line_total'] is not None for r in procurement),
            'total_positions': len(procurement), 'priced_subtotal': subtotal, 'prices_complete': complete,
            'materials_total': subtotal if complete else None,
            'total': None, 'work_total': None, 'scope': 'floor-materials-only',
            'rounding': 'grouped-by-finish', 'price_version': book.version if book else None,
            'price_source': book.source_note if book else None}


class EstimateChanged(ValueError):
    """The caller's revision was replaced before its write acquired the lock."""


@transaction.atomic
def persist_estimate(upload, rooms, analysis_id, expected_id=None, *, initialize=False, purchase_options=None):
    lock_price_configuration()
    upload.refresh_from_db(fields=['ai_summary'])
    current = upload.ai_summary.get('whole_estimate_id')
    if (expected_id is not None and current != expected_id) or (initialize and current is not None):
        raise EstimateChanged('estimate_changed')
    if purchase_options is None and current:
        previous = WholePlanEstimate.objects.filter(pk=current, upload=upload).values_list('snapshot', flat=True).first()
        purchase_options = previous.get('purchase_options') if previous else None
    snapshot = calculate_snapshot(rooms, analysis_id, purchase_options)
    fingerprint = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    record, _ = WholePlanEstimate.objects.get_or_create(upload=upload, fingerprint=fingerprint, defaults={'snapshot': snapshot})
    summary = dict(upload.ai_summary or {})
    summary['whole_estimate_id'] = record.pk
    upload.ai_summary = summary
    upload.save(update_fields=['ai_summary'])
    return record
