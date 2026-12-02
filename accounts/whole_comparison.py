"""Read-only comparison of the exact sent request and locked supplier answer."""
from datetime import date
from decimal import Decimal


def date_text(value):
    if not value:
        return ''
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError
    return date.fromisoformat(value).isoformat()


def compare_terms(sent, offer):
    original = {row['line_id']: row for row in sent['lines']}
    rows = []
    for after in offer['lines']:
        before = original.get(after['line_id'])
        if not before:
            continue
        requested_qty = before.get('purchase_quantity', before['quantity'])
        offered_qty = after.get('purchase_quantity', after['quantity'])
        requested_price, offered_price = before['unit_price'], after['unit_price']
        price_known = requested_price is not None and offered_price is not None
        rows.append({
            'before': before, 'after': after, 'requested_qty': requested_qty,
            'offered_qty': offered_qty,
            'qty_changed': Decimal(requested_qty) != Decimal(offered_qty),
            'price_changed': price_known and Decimal(requested_price) != Decimal(offered_price),
        })
    requested_date = sent.get('delivery_date')
    offered_date = offer.get('delivery_date')
    return {'rows': rows, 'requested_date': requested_date, 'offered_date': offered_date,
            'date_changed': bool(requested_date and offered_date and requested_date != offered_date),
            'requested_subtotal': sent.get('priced_subtotal'),
            'requested_partial': bool(sent.get('unpriced_positions'))}
