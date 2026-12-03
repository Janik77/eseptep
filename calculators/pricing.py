"""Separate, versioned admin quotation. Legacy construction/reference formulas unchanged."""
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from .models import PriceBook
from .material_keys import material_key


def quotation(slug, variant, materials, book, *, include_packs=False, pack_overrides=None):
    if book is None and not pack_overrides:
        return None
    entries = book.entries.filter(calculator_slug=slug, variant_key=variant) if book else []
    if book and not include_packs:
        # Standalone calculators still quote only their original selling unit.
        entries = entries.filter(price_basis='canonical')
    entries = {(p.material_key, p.unit): p for p in entries}
    rows, missing, total = [], [], Decimal('0')
    for row in materials:
        quantity = Decimal(str(row['quantity']))
        if quantity <= 0:
            continue
        price = entries.get((material_key(row['title'], row['unit']), row['unit']))
        override = (pack_overrides or {}).get((row['title'], row['unit'])) if include_packs else None
        coverage = override if override is not None else price.pack_coverage if include_packs and price else None
        metadata = {}
        billed_quantity = quantity
        if coverage is not None:
            billed_quantity = (quantity / coverage).to_integral_value(rounding=ROUND_CEILING)
            metadata = {'price_basis': 'pack', 'pack_coverage': format(coverage.normalize(), 'f'),
                        'purchase_quantity': str(billed_quantity), 'purchase_unit': 'pack',
                        'purchase_covered_quantity': format((billed_quantity * coverage).normalize(), 'f')}
        key = material_key(row['title'], row['unit'])
        details = {'material_key': key, 'material_title': row['title'], 'unit_label': row['unit'],
                   'quantity': str(quantity), **metadata}
        if price is None or (price.price_basis == 'pack' and coverage != price.pack_coverage):
            # A price for one exact pack is not a price for a different pack.
            missing.append(details)
            continue
        unit_price = price.price
        if coverage is not None and price.price_basis == 'canonical':
            unit_price = (price.price * coverage).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            if not unit_price:
                # A positive catalog price must not silently become free after conversion.
                missing.append(details)
                continue
            details['catalog_unit_price'] = str(price.price)
        line_total = (billed_quantity * unit_price).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        total += line_total
        rows.append({**details, 'unit_price': str(unit_price), 'line_total': str(line_total)})
    return {'store_name': book.store_name if book else None, 'version': book.version if book else None,
            'source_note': book.source_note if book else None,
            'price_date': book.price_date.isoformat() if book else None, 'currency': 'KZT',
            'method_version': 'reference-quantities@pilot-exact-match-v2',
            'variant_key': variant, 'rows': rows, 'missing': missing, 'complete': not missing and bool(rows),
            'subtotal': str(total), 'coverage': len(rows), 'required': len(rows) + len(missing)}


def attach_quotation(slug, result):
    book = PriceBook.objects.filter(is_active=True, published_at__isnull=False).first()
    variants = result.get('variants')
    if variants:
        for variant in variants:
            variant['admin_quote'] = quotation(slug, variant['key'], variant['materials'], book)
        result['admin_quote'] = next((v['admin_quote'] for v in variants if v['key'] == result['selected_variant']), None)
    else:
        result['admin_quote'] = quotation(slug, '', result['materials'], book)


def lock_price_configuration():
    """Caller must hold atomic(). A no-op UPDATE also serializes SQLite writers."""
    from django.db import connection
    from django.db.models import F
    from .models import PriceConfigurationLock
    if not connection.in_atomic_block:
        raise RuntimeError('Price configuration lock requires an atomic transaction')
    if PriceConfigurationLock.objects.filter(pk=1).update(revision=F('revision')) != 1:
        raise RuntimeError('Price configuration migration is missing')


def validate_snapshot_version(result):
    from django.core.exceptions import ValidationError
    from django.utils.translation import gettext
    lock_price_configuration()
    active = PriceBook.objects.filter(is_active=True, published_at__isnull=False).first()
    current_version = active.version if active else ''
    snapshot_version = (result.get('admin_quote') or {}).get('version', '')
    if snapshot_version != current_version:
        raise ValidationError(gettext('Прайс изменился. Проверьте новый расчёт и сохраните снова.'))
