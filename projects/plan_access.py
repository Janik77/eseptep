"""Read-only preflight for plan controls. Provider admission stays in analyze()."""
import sqlite3

from django.conf import settings

from core.closed_pilot import pilot_member
from core.local_ai_budget import BudgetError, status
from core.openai_client import AIConfigurationError, validate_configuration

from .models import PlanAnalysisBudget
from .plan_analysis import RESERVATION_CENTS


def plan_ai_state(user):
    if not settings.PLAN_AI_ENABLED:
        return 'unavailable'
    try:
        validate_configuration()
    except AIConfigurationError:
        return 'unavailable'
    closed = settings.ESEPTEP_CLOSED_PILOT
    if (closed or settings.PRODUCTION) and (not closed or not pilot_member(user, paid=True)):
        return 'unavailable'
    ledger = settings.LOCAL_AI_BUDGET_PATH
    combined_demo = settings.CONTRACT_DEMO_ENABLED
    if (closed or combined_demo) and not ledger:
        return 'unavailable'
    if combined_demo:
        from repairs.models import Repair, city_key
        if not (getattr(user, 'is_authenticated', False) and user.is_active):
            return 'unavailable'
        invitations = Repair.objects.filter(project__user=user, city__enabled=True, enabled=True)
        if not any(city_key(city) == key for city, key in invitations.values_list('project__city', 'city__key')):
            return 'unavailable'
    if ledger:
        try:
            if not status(ledger)['next_call_available']:
                return 'unavailable'
        except (BudgetError, OSError, sqlite3.Error):
            return 'unavailable'
    reserved = PlanAnalysisBudget.objects.filter(pk=1).values_list('reserved_cents', flat=True).first() or 0
    if reserved + RESERVATION_CENTS > settings.OPENAI_PILOT_MAX_RESERVED_CENTS:
        return 'unavailable'
    return 'demo' if settings.CONTRACT_OFFLINE_MOCK else 'live'
