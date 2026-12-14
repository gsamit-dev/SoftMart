import json
import logging
from datetime import timedelta

from django.utils import timezone

from .models import FraudAssessment, Order

logger = logging.getLogger(__name__)


def _gemini_fraud_score(signals):
    """
    Ask Gemini to assess fraud risk based on behavioral signals.
    Returns (score, level, reasons) or None if unavailable.
    """
    from django.conf import settings
    api_key = getattr(settings, 'GEMINI_API_KEY', '')
    if not api_key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=api_key)

        prompt = f"""You are a fraud detection system for SoftMart, a digital software marketplace.

Analyze these behavioral signals for a purchase and return a fraud risk assessment.

Signals:
- Recent checkout attempts in last 1 hour: {signals['recent_attempts']}
- Recent order cancellations in last 24 hours: {signals['cancellations']}
- Order/purchase amount (BDT): {signals['amount']}
- Account age in hours: {signals['account_age_hours']}
- Total past successful orders: {signals['past_orders']}
- Items quantity: {signals['quantity']}

Return ONLY a valid JSON object with these exact keys:
{{
  "score": <integer 0-100>,
  "level": "<low|review|high>",
  "reasons": ["<reason1>", "<reason2>"]
}}

Rules:
- score 0-29 = low, 30-59 = review, 60-100 = high
- reasons should be short, specific explanations
- Empty reasons array if score is 0"""

        response = client.models.generate_content(
            model='gemini-3.5-flash-lite',
            contents=prompt,
        )
        text = response.text.strip()
        # extract JSON from response
        import re
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if match:
            data = json.loads(match.group())
            raw_score = data.get('score', 0)
            if isinstance(raw_score, bool):
                return None
            score = max(0, min(100, int(raw_score)))
            # Derive the level from the validated score; do not trust a possibly
            # contradictory classification returned by the language model.
            level = 'high' if score >= 60 else 'review' if score >= 30 else 'low'
            raw_reasons = data.get('reasons', [])
            if not isinstance(raw_reasons, list):
                raw_reasons = []
            reasons = [str(reason).strip()[:240] for reason in raw_reasons if isinstance(reason, (str, int, float)) and str(reason).strip()][:8]
            return score, level, reasons
    except Exception as e:
        logger.warning('Gemini fraud detection failed: %s', e)
    return None


def _rule_based_score(signals):
    """Fallback rule-based fraud scoring."""
    score, reasons = 0, []
    if signals['recent_attempts'] + signals.get('recent_soft', 0) >= 4:
        score += 35
        reasons.append('Multiple checkout attempts in one hour')
    if signals['cancellations'] >= 3:
        score += 30
        reasons.append('Repeated order cancellations in one day')
    if signals['quantity'] >= 5:
        score += 20
        reasons.append('Unusually large software quantity')
    if signals['amount'] >= 50000:
        score += 35
        reasons.append('Unusually high order amount')
    if signals['account_age_hours'] < 24:
        score += 15
        reasons.append('Recently created account')
    score = min(score, 100)
    level = 'high' if score >= 60 else 'review' if score >= 30 else 'low'
    return score, level, reasons


def assess_order_risk(order, quantity, *, amount_override=None):
    now = timezone.now()

    recent_attempts = Order.objects.filter(
        user=order.user, created_at__gte=now - timedelta(hours=1)
    ).exclude(pk=order.pk).count()

    recent_cancellations = Order.objects.filter(
        user=order.user, status='cancelled', created_at__gte=now - timedelta(days=1)
    ).count()

    past_orders = Order.objects.filter(
        user=order.user, status__in=['paid', 'confirmed', 'completed']
    ).count()

    account_age_hours = (
        (now - order.user.created_at).total_seconds() / 3600
        if order.user.created_at else 9999
    )

    signals = {
        'recent_attempts': recent_attempts,
        'cancellations': recent_cancellations,
        'amount': float(order.total_amount if amount_override is None else amount_override),
        'account_age_hours': round(account_age_hours, 1),
        'past_orders': past_orders,
        'quantity': quantity,
    }

    # Try Gemini first, fall back to rules
    result = _gemini_fraud_score(signals)
    if result:
        score, level, reasons = result
    else:
        score, level, reasons = _rule_based_score(signals)

    return FraudAssessment.objects.create(
        order=order, score=score, risk_level=level, reasons=reasons
    )
