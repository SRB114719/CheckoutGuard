from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from app.core.clock import FixedClock
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import AppError
from app.payments import GatewayTimeoutError, MockPaymentGateway

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 18, 12, 30, tzinfo=UTC)

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("payment"),
    pytest.mark.flow("checkout"),
]


@pytest.fixture
def gw_db(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'gateway.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    clock = FixedClock(NOW)
    gateway = MockPaymentGateway()
    with session_factory() as db:
        yield db, clock, gateway
    engine.dispose()


def test_charge_outcomes_idempotency_conflict_and_void_tombstone(gw_db) -> None:
    db, clock, gw = gw_db

    # Succeeded charge + idempotent replay
    c1 = gw.charge(db, clock, gateway_ref="chg_ok_1", amount_minor=15_000, outcome="succeeded")
    assert c1.status == "succeeded"
    c1_replay = gw.charge(db, clock, gateway_ref="chg_ok_1", amount_minor=15_000, outcome="failed")
    assert c1_replay.id == c1.id
    assert c1_replay.status == "succeeded"

    # Replay with mismatched amount_minor raises 409 GATEWAY_REF_CONFLICT
    with pytest.raises(AppError) as conflict:
        gw.charge(db, clock, gateway_ref="chg_ok_1", amount_minor=16_000, outcome="succeeded")
    assert conflict.value.code == "GATEWAY_REF_CONFLICT"
    assert conflict.value.status_code == 409

    # Cannot void a succeeded charge
    with pytest.raises(AppError) as void_err:
        gw.void_charge(db, clock, gateway_ref="chg_ok_1")
    assert void_err.value.code == "GATEWAY_CHARGE_NOT_VOIDABLE"

    # Simulated charge timeout persists status='pending' and raises GatewayTimeoutError
    with pytest.raises(GatewayTimeoutError) as timeout_err:
        gw.charge(db, clock, gateway_ref="chg_timeout_1", amount_minor=20_000, outcome="timeout")
    assert timeout_err.value.code == "GATEWAY_TIMEOUT"
    assert timeout_err.value.gateway_ref == "chg_timeout_1"

    persisted = gw.get_charge(db, gateway_ref="chg_timeout_1")
    assert persisted is not None
    assert persisted.status == "pending"

    # Voiding the pending charge creates a tombstone preventing late settlement
    voided = gw.void_charge(db, clock, gateway_ref="chg_timeout_1", reason="Checkout cancelled")
    assert voided.status == "voided"
    with pytest.raises(AppError) as late_err:
        gw.settle_pending_charge(db, clock, gateway_ref="chg_timeout_1", succeed=True)
    assert late_err.value.code == "GATEWAY_CHARGE_NOT_PENDING"


def test_refund_outcomes_idempotency_and_cumulative_cap(gw_db) -> None:
    db, clock, gw = gw_db

    # Non-succeeded charge cannot be refunded
    failed_charge = gw.charge(
        db, clock, gateway_ref="chg_fail_1", amount_minor=10_000, outcome="failed"
    )
    with pytest.raises(AppError) as not_ref:
        gw.refund_charge(
            db,
            clock,
            gateway_charge_id=failed_charge.id,
            gateway_ref="ref_fail_chg",
            amount_minor=10_000,
        )
    assert not_ref.value.code == "CHARGE_NOT_REFUNDABLE"

    charge = gw.charge(db, clock, gateway_ref="chg_ok_2", amount_minor=10_000, outcome="succeeded")

    # A failed refund does not consume cumulative refundable balance
    r_failed = gw.refund_charge(
        db,
        clock,
        gateway_charge_id=charge.id,
        gateway_ref="ref_1_fail",
        amount_minor=6_000,
        outcome="failed",
    )
    assert r_failed.status == "failed"

    # Timeout persists status='unknown' and raises GatewayTimeoutError (consumes balance)
    with pytest.raises(GatewayTimeoutError):
        gw.refund_charge(
            db,
            clock,
            gateway_charge_id=charge.id,
            gateway_ref="ref_2_timeout",
            amount_minor=4_000,
            outcome="timeout",
        )
    persisted_ref = gw.get_refund(db, gateway_ref="ref_2_timeout")
    assert persisted_ref is not None
    assert persisted_ref.status == "unknown"

    # Remaining balance is 6_000; requesting 6_001 raises REFUND_AMOUNT_EXCEEDED
    with pytest.raises(AppError) as cap_err:
        gw.refund_charge(
            db,
            clock,
            gateway_charge_id=charge.id,
            gateway_ref="ref_3_over",
            amount_minor=6_001,
            outcome="succeeded",
        )
    assert cap_err.value.code == "REFUND_AMOUNT_EXCEEDED"
    assert cap_err.value.status_code == 409

    # Exact remaining 6_000 succeeds + idempotent replay works, mismatching amount conflicts
    r_ok = gw.refund_charge(
        db,
        clock,
        gateway_charge_id=charge.id,
        gateway_ref="ref_3_ok",
        amount_minor=6_000,
        outcome="succeeded",
    )
    assert r_ok.status == "succeeded"
    assert (
        gw.refund_charge(
            db,
            clock,
            gateway_charge_id=charge.id,
            gateway_ref="ref_3_ok",
            amount_minor=6_000,
            outcome="failed",
        ).id
        == r_ok.id
    )
    with pytest.raises(AppError) as ref_conflict:
        gw.refund_charge(
            db,
            clock,
            gateway_charge_id=charge.id,
            gateway_ref="ref_3_ok",
            amount_minor=5_000,
            outcome="succeeded",
        )
    assert ref_conflict.value.code == "GATEWAY_REF_CONFLICT"
