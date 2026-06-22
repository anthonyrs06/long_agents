"""Billing-failure circuit breaker on TickEngine."""

from condor.trading_agent.engine import is_billing_failure_response


def test_is_billing_failure_response_matches_anthropic_message():
    text = (
        "(managed session error: Your credit balance is too low to access "
        "the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits.)"
    )
    assert is_billing_failure_response(text)


def test_is_billing_failure_response_ignores_unrelated_errors():
    assert not is_billing_failure_response("(timed out)")
    assert not is_billing_failure_response("overloaded model")
