"""Tests for the prop firm compliance rules engine.

These exercise the real API:
``check_compliance(trade_data, account_data) -> List[ComplianceViolation]``.

Two conventions are used throughout:

* ``check_compliance`` reads the wall clock to evaluate trading-hours rules, so an
  autouse fixture freezes it to midday. Tests that care about time set it explicitly.
* Defects that are known and unfixed are recorded as ``xfail(strict=True)`` rather
  than omitted. They describe the behaviour the engine *should* have; when one is
  fixed, strict mode turns the unexpected pass into a failure, forcing the marker
  to be removed rather than left to rot.
"""

from datetime import datetime

import pytest

import prop_firm_compliance_engine as pfce
from prop_firm_compliance_engine import (
    ApexTraderFundingRules,
    FTMORules,
    PropFirmComplianceEngine,
    ViolationSeverity,
    ViolationType,
)

# A Wednesday at 12:00, inside every trading window, so session rules stay quiet
# unless a test deliberately moves the clock.
MIDDAY = datetime(2025, 6, 25, 12, 0)


def freeze(monkeypatch, when):
    """Pin ``datetime.now()`` as seen from inside the engine module."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return when

    monkeypatch.setattr(pfce, "datetime", FrozenDateTime)


@pytest.fixture(autouse=True)
def _default_clock(monkeypatch):
    freeze(monkeypatch, MIDDAY)


def types_of(violations):
    return {v.violation_type for v in violations}


def apex_account(**overrides):
    """A compliant Apex account. Override single keys to make it non-compliant."""
    account = {
        "account_size": 25_000,
        "daily_pnl": 0.0,
        "max_drawdown": 0.0,
        "total_profits": 10_000.0,
    }
    account.update(overrides)
    return account


def ftmo_account(**overrides):
    account = {
        "account_size": 50_000,
        "daily_pnl": 0.0,
        "drawdown_from_high": 0.0,
    }
    account.update(overrides)
    return account


def trade(**overrides):
    order = {"symbol": "ES", "quantity": 1, "side": "BUY", "risk_amount": 100.0}
    order.update(overrides)
    return order


# --------------------------------------------------------------------------
# Tier tables
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "account_size, daily_loss, max_loss, profit_target, max_position",
    [
        (25_000, 1_000, 2_000, 3_000, 5),   # top of tier 1, bound is inclusive
        (25_001, 2_000, 3_000, 4_000, 7),   # first dollar into tier 2
        (50_000, 2_000, 3_000, 4_000, 7),   # top of tier 2
        (50_001, 3_000, 5_000, 6_000, 10),  # first dollar into tier 3
        (100_000, 3_000, 5_000, 6_000, 10),
    ],
)
def test_apex_tier_boundaries(account_size, daily_loss, max_loss, profit_target, max_position):
    rules = ApexTraderFundingRules().get_rules(account_size)

    assert rules.daily_loss_limit == daily_loss
    assert rules.max_loss_limit == max_loss
    assert rules.profit_target == profit_target
    assert rules.max_position_size == max_position


@pytest.mark.parametrize(
    "account_size, daily_loss, max_loss, profit_target",
    [
        (10_000, 500, 1_000, 1_000),
        (10_001, 1_250, 2_500, 2_500),
        (25_000, 1_250, 2_500, 2_500),
        (50_000, 2_500, 5_000, 5_000),
        (50_001, 5_000, 10_000, 10_000),
        (200_000, 5_000, 10_000, 10_000),
    ],
)
def test_ftmo_tier_boundaries(account_size, daily_loss, max_loss, profit_target):
    rules = FTMORules().get_rules(account_size)

    assert rules.daily_loss_limit == daily_loss
    assert rules.max_loss_limit == max_loss
    assert rules.profit_target == profit_target


@pytest.mark.parametrize(
    "account_size, forbidden",
    [
        (25_000, {"CRYPTO", "PENNY_STOCKS", "OPTIONS"}),
        (50_000, {"CRYPTO", "PENNY_STOCKS"}),
        (100_000, {"CRYPTO"}),
    ],
)
def test_apex_instrument_restrictions_relax_as_the_account_grows(account_size, forbidden):
    rules = ApexTraderFundingRules().get_rules(account_size)

    assert set(rules.forbidden_instruments) == forbidden


# --------------------------------------------------------------------------
# Apex rules
# --------------------------------------------------------------------------

def test_a_compliant_apex_trade_produces_no_violations():
    assert ApexTraderFundingRules().check_compliance(trade(), apex_account()) == []


@pytest.mark.parametrize(
    "daily_pnl, breached",
    [
        (-999.0, False),
        (-1_000.0, True),   # exactly at the limit already counts as a breach
        (-1_001.0, True),
    ],
)
def test_apex_daily_loss_limit_boundary(daily_pnl, breached):
    violations = ApexTraderFundingRules().check_compliance(
        trade(), apex_account(daily_pnl=daily_pnl)
    )

    assert (ViolationType.DAILY_LOSS_LIMIT in types_of(violations)) is breached


@pytest.mark.parametrize(
    "max_drawdown, breached",
    [
        (-1_999.0, False),
        (-2_000.0, True),
        (-2_500.0, True),
    ],
)
def test_apex_trailing_max_loss_boundary(max_drawdown, breached):
    violations = ApexTraderFundingRules().check_compliance(
        trade(), apex_account(max_drawdown=max_drawdown)
    )

    assert (ViolationType.MAX_LOSS_LIMIT in types_of(violations)) is breached


def test_apex_breaching_the_daily_limit_is_fatal_not_a_warning():
    violations = ApexTraderFundingRules().check_compliance(
        trade(), apex_account(daily_pnl=-5_000.0)
    )
    breach = next(v for v in violations if v.violation_type is ViolationType.DAILY_LOSS_LIMIT)

    assert breach.severity is ViolationSeverity.BREACH
    assert breach.limit_value == -1_000


@pytest.mark.parametrize(
    "quantity, flagged",
    [
        (5, False),  # exactly at the cap is allowed
        (6, True),
    ],
)
def test_apex_position_size_boundary(quantity, flagged):
    violations = ApexTraderFundingRules().check_compliance(
        trade(quantity=quantity), apex_account()
    )

    assert (ViolationType.POSITION_SIZE in types_of(violations)) is flagged


@pytest.mark.parametrize("symbol", ["CRYPTO", "crypto", "Crypto"])
def test_apex_forbidden_instrument_check_is_case_insensitive(symbol):
    violations = ApexTraderFundingRules().check_compliance(
        trade(symbol=symbol), apex_account()
    )

    assert ViolationType.FORBIDDEN_INSTRUMENT in types_of(violations)


def test_apex_penny_stocks_are_forbidden_on_small_accounts_only():
    rules = ApexTraderFundingRules()
    order = trade(symbol="PENNY_STOCKS")

    small = rules.check_compliance(order, apex_account(account_size=25_000))
    large = rules.check_compliance(order, apex_account(account_size=100_000))

    assert ViolationType.FORBIDDEN_INSTRUMENT in types_of(small)
    assert ViolationType.FORBIDDEN_INSTRUMENT not in types_of(large)


@pytest.mark.parametrize(
    "hour, minute, flagged",
    [
        (9, 29, True),
        (9, 30, False),  # session open
        (16, 0, False),  # session close is inclusive
        (16, 1, True),
    ],
)
def test_apex_flags_trades_outside_the_session(monkeypatch, hour, minute, flagged):
    freeze(monkeypatch, datetime(2025, 6, 25, hour, minute))

    violations = ApexTraderFundingRules().check_compliance(trade(), apex_account())

    assert (ViolationType.TIME_RESTRICTION in types_of(violations)) is flagged


@pytest.mark.parametrize(
    "daily_pnl, total_profits, flagged",
    [
        (200.0, 1_000.0, False),  # 20% of total profits
        (300.0, 1_000.0, False),  # exactly 30% is still allowed
        (400.0, 1_000.0, True),   # 40% breaks the consistency rule
    ],
)
def test_apex_consistency_rule(daily_pnl, total_profits, flagged):
    violations = ApexTraderFundingRules().check_compliance(
        trade(), apex_account(daily_pnl=daily_pnl, total_profits=total_profits)
    )

    assert (ViolationType.CONSISTENCY_RULE in types_of(violations)) is flagged


def test_apex_consistency_breach_is_only_a_warning():
    violations = ApexTraderFundingRules().check_compliance(
        trade(), apex_account(daily_pnl=900.0, total_profits=1_000.0)
    )
    warning = next(v for v in violations if v.violation_type is ViolationType.CONSISTENCY_RULE)

    assert warning.severity is ViolationSeverity.WARNING


# --------------------------------------------------------------------------
# FTMO rules
# --------------------------------------------------------------------------

def test_a_compliant_ftmo_trade_produces_no_violations():
    assert FTMORules().check_compliance(trade(), ftmo_account()) == []


@pytest.mark.parametrize(
    "risk_amount, flagged",
    [
        (999.0, False),
        (1_000.0, False),  # exactly 2% of a 50k account is allowed
        (1_001.0, True),
    ],
)
def test_ftmo_two_percent_risk_boundary(risk_amount, flagged):
    violations = FTMORules().check_compliance(
        trade(risk_amount=risk_amount), ftmo_account()
    )

    assert (ViolationType.POSITION_SIZE in types_of(violations)) is flagged


def test_ftmo_measures_drawdown_from_the_high_water_mark():
    violations = FTMORules().check_compliance(
        trade(), ftmo_account(drawdown_from_high=-5_000.0)
    )

    assert ViolationType.MAX_LOSS_LIMIT in types_of(violations)


def test_ftmo_does_not_apply_session_hours(monkeypatch):
    """Unlike Apex, FTMO trades around the clock, so 3am must not be flagged."""
    freeze(monkeypatch, datetime(2025, 6, 25, 3, 0))

    violations = FTMORules().check_compliance(trade(), ftmo_account())

    assert ViolationType.TIME_RESTRICTION not in types_of(violations)


# --------------------------------------------------------------------------
# Engine dispatch
# --------------------------------------------------------------------------

@pytest.mark.parametrize("firm", ["apex", "Apex", "APEX"])
def test_engine_firm_lookup_is_case_insensitive(firm):
    engine = PropFirmComplianceEngine()

    violations = engine.check_trade_compliance(firm, trade(quantity=99), apex_account())

    assert ViolationType.POSITION_SIZE in types_of(violations)


def test_engine_accumulates_violation_history():
    engine = PropFirmComplianceEngine()

    engine.check_trade_compliance("apex", trade(), apex_account(daily_pnl=-5_000.0))
    engine.check_trade_compliance("apex", trade(), apex_account(max_drawdown=-9_000.0))

    assert len(engine.violation_history) == 2


def test_engine_reports_unregistered_firms_as_compliant():
    """Pins current behaviour. TopStep and Leeloo appear in the dashboard firm
    list but map to ``None``, and an empty list is indistinguishable from a pass.
    See the matching xfail below for the behaviour this should have.
    """
    engine = PropFirmComplianceEngine()

    assert engine.check_trade_compliance("topstep", trade(quantity=999), apex_account()) == []


@pytest.mark.parametrize(
    "daily_pnl, expected_status",
    [
        (-500.0, "SAFE"),
        (-600.0, "WARNING"),
        (-800.0, "DANGER"),
        (-1_000.0, "BREACH"),
    ],
)
def test_status_escalates_with_daily_loss_usage(daily_pnl, expected_status):
    engine = PropFirmComplianceEngine()

    status = engine.get_real_time_compliance_status("apex", apex_account(daily_pnl=daily_pnl))

    assert status["status"] == expected_status


def test_status_reports_an_error_for_unknown_firms():
    engine = PropFirmComplianceEngine()

    assert engine.get_real_time_compliance_status("topstep", apex_account())["status"] == "error"


# --------------------------------------------------------------------------
# Known defects. Each describes the behaviour the engine *should* have.
# --------------------------------------------------------------------------

@pytest.mark.xfail(
    strict=True,
    reason="KeyError: account_data['max_drawdown'] is indexed rather than .get()",
)
def test_apex_tolerates_an_account_without_drawdown_data():
    ApexTraderFundingRules().check_compliance(
        trade(), {"account_size": 25_000, "daily_pnl": -100.0}
    )


@pytest.mark.xfail(
    strict=True,
    reason="KeyError: account_data['drawdown_from_high'] is indexed rather than .get()",
)
def test_ftmo_tolerates_an_account_without_drawdown_data():
    FTMORules().check_compliance(
        trade(), {"account_size": 50_000, "daily_pnl": -100.0}
    )


@pytest.mark.xfail(
    strict=True,
    reason="Unregistered firms return [], reading as compliant rather than rejected",
)
def test_unregistered_firm_is_rejected_rather_than_passed():
    engine = PropFirmComplianceEngine()

    with pytest.raises(Exception):
        engine.check_trade_compliance("topstep", trade(), apex_account())


@pytest.mark.xfail(
    strict=True,
    reason="Consistency rule defaults total_profits to 1, so any profit over $0.30 reads as >30%",
)
def test_consistency_rule_stays_quiet_when_total_profits_are_unknown():
    violations = ApexTraderFundingRules().check_compliance(
        trade(), {"account_size": 25_000, "daily_pnl": 100.0, "max_drawdown": 0.0}
    )

    assert ViolationType.CONSISTENCY_RULE not in types_of(violations)


@pytest.mark.xfail(
    strict=True,
    reason="Status uses abs(daily_pnl), so a profitable day consumes the loss budget",
)
def test_a_profitable_day_does_not_consume_the_daily_loss_budget():
    engine = PropFirmComplianceEngine()

    status = engine.get_real_time_compliance_status("apex", apex_account(daily_pnl=2_000.0))

    assert status["status"] == "SAFE"


@pytest.mark.xfail(
    strict=True,
    reason="Session window is labelled EST but compared against naive local time",
)
def test_session_hours_respect_the_declared_timezone(monkeypatch):
    """19:30 UTC is 15:30 in New York, mid-session. On a UTC host the naive
    comparison flags it, which would mark most of the real session non-compliant.
    """
    freeze(monkeypatch, datetime(2025, 6, 25, 19, 30))

    violations = ApexTraderFundingRules().check_compliance(trade(), apex_account())

    assert ViolationType.TIME_RESTRICTION not in types_of(violations)
