"""Preliminary category quantities for an estimate scoped to a single room.

The standalone calculators remain unchanged. Only named measurements or an
identical known floor area can become calculator inputs. Results never contain
reference prices, and every reference-kit quantity stays marked preliminary
until separately checked. No persistence, AI, or supplier interaction here.
"""
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError

from calculators.definitions import CALCULATORS_BY_SLUG
from calculators.material_keys import material_key
from calculators.services import calculate_materials
from calculators.validation import InputValidationError, validate_calculator_input

# Public slugs for the main room engine, not duplicate legacy applications.
PRIMARY_SCOPES = frozenset((
    'malyarka', 'natyazhnoy-potolok', 'plitka-keramogranit', 'laminat-spc-parket',
))

# Calculator field -> exact explicit field. An optional second mapping is the
# semantically equivalent room geometry fallback. Do not add inferred routes,
# opening counts, wall areas, heated areas or demolition surface areas here.
ADAPTERS = {
    'demontazh': ({'area': 'demolition_area', 'demolition_type': 'demolition_type'}, {}),
    'elektrika': ({'area': 'electrical_floor_area', 'rooms': 'rooms'}, {'area': 'floor_area'}),
    'santehnika': ({'area': 'plumbing_floor_area', 'bathrooms': 'bathrooms'}, {}),
    'shtukaturka': ({'area': 'plaster_area', 'thickness': 'plaster_thickness_cm'}, {'area': 'wall_area'}),
    'gipsokarton-potolok': ({'area': 'drywall_area', 'rooms': 'rooms', 'construction_type': 'construction_type'}, {}),
    'nalivnoy-pol': ({'area': 'leveling_area', 'thickness': 'leveling_thickness_cm'}, {'area': 'floor_area'}),
    'dveri': ({'count': 'door_count'}, {}),
    'teplyy-pol': ({'area': 'heated_area', 'type': 'heating_type'}, {}),
}

# Human checks needed for a supplier-ready list beyond a scaled reference kit.
REVIEW_FIELDS = {
    'demontazh': ('surfaces_and_existing_materials', 'debris_disposal'),
    'elektrika': ('point_schedule', 'cable_routes', 'protective_devices'),
    'santehnika': ('fixture_schedule', 'pipe_routes'),
    'shtukaturka': ('substrate_and_product_specification',),
    'gipsokarton-potolok': ('construction_dimensions', 'board_and_frame_specification'),
    'nalivnoy-pol': ('substrate_and_primer_consumption',),
    'dveri': ('opening_dimensions', 'door_and_fittings_specification'),
    'teplyy-pol': ('unheated_zones', 'heating_layout_and_specification'),
}


def category_estimate(slug, measurements=None, geometry=None):
    """Return JSON-safe status, input provenance, preliminary items and questions.

    `geometry` is verified room geometry only, using `floor_area` or
    `wall_area`. Explicit values override geometry, even when invalid, so an
    erroneous correction is never silently replaced with the old measurement.
    Use `materials` for a planning preview; a supplier request must separately
    confirm the preliminary quantities/specifications.
    """
    measurements = measurements if isinstance(measurements, Mapping) else {}
    geometry = geometry if isinstance(geometry, Mapping) else {}
    if slug in PRIMARY_SCOPES:
        return {'slug': slug, 'status': 'primary', 'materials': []}
    if slug not in ADAPTERS:
        raise ValueError('Unknown category')
    mapping, fallback = ADAPTERS[slug]
    data, sources = {}, {}
    for name, field in mapping.items():
        value = measurements.get(field)
        if value not in (None, ''):
            data[name], sources[field] = value, 'explicit'
        elif name in fallback and geometry.get(fallback[name]) not in (None, ''):
            data[name], sources[field] = geometry[fallback[name]], 'verified_room_geometry'
    if 'selected_variant' in measurements:
        data['selected_variant'] = measurements['selected_variant']
    result = {
        'slug': slug, 'status': 'needs_input', 'inputs': {}, 'sources': sources,
        'missing': [field for name, field in mapping.items() if name not in data],
        'invalid': {}, 'review': list(REVIEW_FIELDS[slug]), 'materials': [],
        'recipe_version': None, 'parameters': None,
    }
    if result['missing']:
        return result
    calculator = CALCULATORS_BY_SLUG[slug]
    try:
        cleaned = validate_calculator_input(calculator, data)
        output = calculate_materials(calculator, cleaned)
    except InputValidationError as error:
        result['invalid'] = {mapping.get(key, key): str(message) for key, message in error.errors.items()}
        return result
    except ValidationError as error:
        result['status'] = 'recipe_unavailable'
        result['invalid'] = {'recipe': ' '.join(error.messages)}
        return result
    result.update(
        status='preliminary', inputs={mapping.get(k, k): v for k, v in cleaned.items()},
        recipe_version=(output.get('recipe_snapshot') or {}).get('version'),
        parameters=output.get('parameter_snapshot'),
    )
    for row in output['materials']:
        try:
            quantity = Decimal(str(row['quantity']))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if not quantity.is_finite() or quantity <= 0:
            continue
        title, unit = row['title'], row['unit']
        result['materials'].append({
            'title': title, 'unit': unit, 'quantity': format(quantity, 'f'),
            'material_key': row.get('material_key') or material_key(title, unit),
            'calculator_slug': slug, 'variant': output.get('selected_variant', ''),
            'basis': 'configured_preview' if row.get('configured_rule') else 'reference_preview',
            'unit_price': None, 'line_total': None,
        })
    return result
