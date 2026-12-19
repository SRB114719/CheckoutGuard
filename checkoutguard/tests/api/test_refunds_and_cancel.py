from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from alembic import command
from app.core.clock import FixedClock
from app.core.config import Settings
from app.main import create_app
from app.models import Coupon, Inventory, Product, Refund
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD, seed_demo_data
from app.services.inventory_service import get_on_hand_ledger_sum

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("payment"),
    pytest.mark.flow("refund"),
]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_TIME = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)

DEMO_ADDRESS = {
    "full_name": "Rohan Mehta",
    "line1": "15 Residency Road",
    "city": "Bengaluru",
    "state": "Karnataka",
    "postal_code": "560025",
    "country": "IN",
}


@pytest.fixture
def m29_env(tmp_path: Path):
    db_url = f"sqlite:///{(tmp_path / 'm29.db').as_posix()}"
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    clock = FixedClock(START_TIME)
    settings = Settings(environment="test", database_url=db_url)
    app = create_app(settings=settings, clock=clock)
    with app.state.session_factory() as db:
        seed_demo_data(db, clock=clock)
        db.add_all(
            [
                Coupon(
                    code="TENOFF",
                    discount_type="percent_bp",
                    discount_value=1_000,
                    min_order_minor=10_000,
                    max_uses=10,
                    starts_at=START_TIME - timedelta(hours=1),
                    ends_at=START_TIME + timedelta(days=2),
                    is_active=True,
                    created_at=START_TIME,
                    updated_at=START_TIME,
                ),
                Coupon(
                    code="COMP100",
                    discount_type="percent_bp",
                    discount_value=10_000,
                    min_order_minor=0,
                    max_uses=10,
                    is_active=True,
                    created_at=START_TIME,
                    updated_at=START_TIME,
                ),
            ]
        )
        db.commit()

    with TestClient(app) as client:
        yield client, app, clock, settings


def _login(client: TestClient, email: str) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": DEFAULT_DEMO_PASSWORD},
    )
    assert res.status_code == 200
    return res.json()["csrf_token"]


def _place_order(
    client: TestClient,
    csrf_header_name: str,
    csrf: str,
    *,
    product_id: int,
    quantity: int,
    idem_key: str,
    payment_token: str = "tok_visa",
    coupon_code: str | None = None,
):
    add_res = client.post(
        "/api/v1/cart/items",
        json={"product_id": product_id, "quantity": quantity},
        headers={csrf_header_name: csrf},
    )
    assert add_res.status_code == 200
    return client.post(
        "/api/v1/checkout",
        json={
            "shipping_address": DEMO_ADDRESS,
            "coupon_code": coupon_code,
            "payment_token": payment_token,
        },
        headers={csrf_header_name: csrf, "Idempotency-Key": idem_key},
    )


def test_cancel_pending_payment_voids_tombstone_and_releases_stock_and_coupon(m29_env) -> None:
    client, app, clock, settings = m29_env
    csrf = _login(client, "customer@checkoutguard.demo")

    with app.state.session_factory() as db:
        headset = db.scalar(select(Product).where(Product.sku == "CG-ELEC-002"))
        assert headset is not None
        headset_id = headset.id

    timed_out = _place_order(
        client,
        settings.csrf_header_name,
        csrf,
        product_id=headset_id,
        quantity=2,
        idem_key="idem-cancel-pending",
        payment_token="tok_timeout",
        coupon_code="TENOFF",
    )
    assert timed_out.status_code == 504
    gateway_ref = timed_out.json()["error"]["details"]["gateway_ref"]
    order_id = int(gateway_ref.removeprefix("chg_ord_"))

    # Missing CSRF -> 403
    assert client.post(f"/api/v1/orders/{order_id}/cancel").status_code == 403

    cancelled = client.post(
        f"/api/v1/orders/{order_id}/cancel",
        json={"reason": "Took too long"},
        headers={settings.csrf_header_name: csrf},
    )
    assert cancelled.status_code == 200
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["payment"]["status"] == "voided"
    assert [h["to_status"] for h in body["status_history"]] == ["pending_payment", "cancelled"]

    # Repeat cancel is idempotent and does not double-release stock or coupon
    again = client.post(
        f"/api/v1/orders/{order_id}/cancel",
        headers={settings.csrf_header_name: csrf},
    )
    assert again.status_code == 200
    assert again.json()["status"] == "cancelled"

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == headset_id))
        coupon = db.scalar(select(Coupon).where(Coupon.code == "TENOFF"))
        assert inv is not None and inv.on_hand == 15 and inv.reserved == 0
        assert coupon is not None and coupon.used_count == 0

        # Late gateway settlement is blocked by the voided tombstone
        from app.core.errors import AppError

        with pytest.raises(AppError) as exc:
            app.state.gateway.settle_pending_charge(
                db, clock, gateway_ref=gateway_ref, succeed=True
            )
        assert exc.value.code == "GATEWAY_CHARGE_NOT_PENDING"


def test_cancel_paid_order_and_zero_total_order_restores_stock(m29_env) -> None:
    client, app, _, settings = m29_env
    csrf = _login(client, "customer@checkoutguard.demo")

    with app.state.session_factory() as db:
        cable = db.scalar(select(Product).where(Product.sku == "CG-ACC-001"))
        assert cable is not None
        cable_id = cable.id

    paid_res = _place_order(
        client,
        settings.csrf_header_name,
        csrf,
        product_id=cable_id,
        quantity=3,
        idem_key="idem-paid-cancel",
    )
    assert paid_res.status_code == 201
    paid_order_id = paid_res.json()["id"]

    # Cancelling a paid order issues gateway refund, restores stock, and keeps payment 'succeeded'
    cancelled_paid = client.post(
        f"/api/v1/orders/{paid_order_id}/cancel",
        json={"reason": "Changed mind"},
        headers={settings.csrf_header_name: csrf},
    )
    assert cancelled_paid.status_code == 200
    cbody = cancelled_paid.json()
    assert cbody["status"] == "refunded"
    assert cbody["payment"]["status"] == "succeeded"
    assert len(cbody["refunds"]) == 1
    assert cbody["refunds"][0]["status"] == "succeeded"

    # Zero-total paid order cancels to 'cancelled' and restores stock
    zero_res = _place_order(
        client,
        settings.csrf_header_name,
        csrf,
        product_id=cable_id,
        quantity=2,
        idem_key="idem-zero-cancel",
        coupon_code="COMP100",
    )
    assert zero_res.status_code == 201
    zero_id = zero_res.json()["id"]

    cancelled_zero = client.post(
        f"/api/v1/orders/{zero_id}/cancel",
        headers={settings.csrf_header_name: csrf},
    )
    assert cancelled_zero.status_code == 200
    assert cancelled_zero.json()["status"] == "cancelled"

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == cable_id))
        assert inv is not None and inv.on_hand == 60 and inv.reserved == 0
        assert get_on_hand_ledger_sum(db, cable_id) == 60


def test_admin_refund_rbac_attempts_idempotency_and_max_attempts(m29_env) -> None:
    client, app, _, settings = m29_env
    cust_csrf = _login(client, "customer@checkoutguard.demo")

    with app.state.session_factory() as db:
        stand = db.scalar(select(Product).where(Product.sku == "CG-OFF-001"))
        assert stand is not None
        stand_id = stand.id

    ord_a = _place_order(
        client,
        settings.csrf_header_name,
        cust_csrf,
        product_id=stand_id,
        quantity=2,
        idem_key="idem-ref-a",
    ).json()
    ord_b = _place_order(
        client,
        settings.csrf_header_name,
        cust_csrf,
        product_id=stand_id,
        quantity=1,
        idem_key="idem-ref-b",
    ).json()

    # Customer cannot call admin refund -> 403 FORBIDDEN
    forbid = client.post(
        f"/api/v1/admin/orders/{ord_a['id']}/refund",
        headers={settings.csrf_header_name: cust_csrf},
    )
    assert forbid.status_code == 403
    assert forbid.json()["error"]["code"] == "FORBIDDEN"

    client.cookies.clear()
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    admin_headers = {settings.csrf_header_name: admin_csrf}

    # Attempt 1 on ord_a fails -> 402 REFUND_FAILED, stock NOT restored (on_hand == 27)
    fail_1 = client.post(
        f"/api/v1/admin/orders/{ord_a['id']}/refund",
        json={"reason": "Damaged", "payment_token": "tok_refund_fail"},
        headers={**admin_headers, "Idempotency-Key": "ref-a-1"},
    )
    assert fail_1.status_code == 402
    assert fail_1.json()["error"]["code"] == "REFUND_FAILED"
    assert fail_1.json()["error"]["details"]["attempt_number"] == 1

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == stand_id))
        assert inv is not None and inv.on_hand == 27

    # Attempt 2 on ord_a succeeds -> 200, stock restored (+2 -> 29), payment stays 'succeeded'
    ok_2 = client.post(
        f"/api/v1/admin/orders/{ord_a['id']}/refund",
        json={"reason": "Damaged", "payment_token": "tok_refund_ok"},
        headers={**admin_headers, "Idempotency-Key": "ref-a-2"},
    )
    assert ok_2.status_code == 200
    ok_body = ok_2.json()
    assert ok_body["status"] == "refunded"
    assert ok_body["payment"]["status"] == "succeeded"
    assert [r["attempt_number"] for r in ok_body["refunds"]] == [1, 2]
    assert [r["status"] for r in ok_body["refunds"]] == ["failed", "succeeded"]

    # Idempotent replay of ref-a-2 returns identical 200; mismatched payload returns 409
    replay = client.post(
        f"/api/v1/admin/orders/{ord_a['id']}/refund",
        json={"reason": "Damaged", "payment_token": "tok_refund_ok"},
        headers={**admin_headers, "Idempotency-Key": "ref-a-2"},
    )
    assert replay.status_code == 200
    assert replay.json() == ok_body

    conflict = client.post(
        f"/api/v1/admin/orders/{ord_a['id']}/refund",
        json={"reason": "Different reason", "payment_token": "tok_refund_ok"},
        headers={**admin_headers, "Idempotency-Key": "ref-a-2"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

    with app.state.session_factory() as db:
        assert get_on_hand_ledger_sum(db, stand_id) == 29

    # Exhaust 3 failed refund attempts on ord_b; 4th attempt returns MAX_REFUND_ATTEMPTS_EXCEEDED
    for att in range(1, 4):
        res = client.post(
            f"/api/v1/admin/orders/{ord_b['id']}/refund",
            json={"payment_token": "tok_refund_fail"},
            headers={**admin_headers, "Idempotency-Key": f"ref-b-{att}"},
        )
        assert res.status_code == 402

    fourth = client.post(
        f"/api/v1/admin/orders/{ord_b['id']}/refund",
        json={"payment_token": "tok_refund_ok"},
        headers={**admin_headers, "Idempotency-Key": "ref-b-4"},
    )
    assert fourth.status_code == 409
    assert fourth.json()["error"]["code"] == "MAX_REFUND_ATTEMPTS_EXCEEDED"


def test_refund_timeout_guardrail_and_reconcile_endpoints(m29_env) -> None:
    client, app, clock, settings = m29_env
    cust_csrf = _login(client, "customer@checkoutguard.demo")

    with app.state.session_factory() as db:
        kbd = db.scalar(select(Product).where(Product.sku == "CG-ELEC-001"))
        assert kbd is not None
        kbd_id = kbd.id

    # 1) Create a timed-out checkout order and recover it via admin reconcile
    co_timeout = _place_order(
        client,
        settings.csrf_header_name,
        cust_csrf,
        product_id=kbd_id,
        quantity=1,
        idem_key="idem-rec-co",
        payment_token="tok_timeout",
    )
    assert co_timeout.status_code == 504
    chg_ref = co_timeout.json()["error"]["details"]["gateway_ref"]
    order_id = int(chg_ref.removeprefix("chg_ord_"))

    client.cookies.clear()
    admin_csrf = _login(client, "admin@checkoutguard.demo")
    admin_headers = {settings.csrf_header_name: admin_csrf}

    # Before gateway settles, reconcile reports charge_still_pending
    still_pending = client.post(
        f"/api/v1/admin/orders/{order_id}/reconcile",
        headers=admin_headers,
    )
    assert still_pending.status_code == 200
    assert still_pending.json()["action_taken"] == "charge_still_pending"

    with app.state.session_factory() as db:
        app.state.gateway.settle_pending_charge(db, clock, gateway_ref=chg_ref, succeed=True)

    rec_paid = client.post(
        f"/api/v1/admin/orders/{order_id}/reconcile",
        headers=admin_headers,
    )
    assert rec_paid.status_code == 200
    assert rec_paid.json()["action_taken"] == "settled_paid"
    assert rec_paid.json()["order"]["status"] == "paid"

    # 2) Trigger a timed-out refund on the now-paid order
    ref_payload = {"reason": "Defective keycap", "payment_token": "tok_refund_timeout"}
    ref_timeout = client.post(
        f"/api/v1/admin/orders/{order_id}/refund",
        json=ref_payload,
        headers={**admin_headers, "Idempotency-Key": "ref-timeout-key"},
    )
    assert ref_timeout.status_code == 504
    assert ref_timeout.json()["error"]["code"] == "GATEWAY_TIMEOUT"
    ref_gw_ref = ref_timeout.json()["error"]["details"]["gateway_ref"]

    # Guardrail 2: retrying with the SAME Idempotency-Key while pending/unknown returns 409
    retry_same_key = client.post(
        f"/api/v1/admin/orders/{order_id}/refund",
        json=ref_payload,
        headers={**admin_headers, "Idempotency-Key": "ref-timeout-key"},
    )
    assert retry_same_key.status_code == 409
    assert retry_same_key.json()["error"]["code"] == "REFUND_PENDING_RECONCILIATION"

    with app.state.session_factory() as db:
        # Stock has not been restored yet (25 - 1 = 24)
        inv = db.scalar(select(Inventory).where(Inventory.product_id == kbd_id))
        assert inv is not None and inv.on_hand == 24
        assert db.scalar(select(Refund.attempt_number).where(Refund.order_id == order_id)) == 1

        # Gateway settles refund out-of-band
        app.state.gateway.settle_pending_refund(db, clock, gateway_ref=ref_gw_ref, succeed=True)

    rec_ref = client.post(
        f"/api/v1/admin/orders/{order_id}/reconcile",
        headers=admin_headers,
    )
    assert rec_ref.status_code == 200
    assert rec_ref.json()["action_taken"] == "refund_settled_succeeded"
    assert rec_ref.json()["order"]["status"] == "refunded"
    assert rec_ref.json()["order"]["payment"]["status"] == "succeeded"

    # Replaying original Idempotency-Key now returns the settled 200 response
    settled_replay = client.post(
        f"/api/v1/admin/orders/{order_id}/refund",
        json=ref_payload,
        headers={**admin_headers, "Idempotency-Key": "ref-timeout-key"},
    )
    assert settled_replay.status_code == 200
    assert settled_replay.json()["status"] == "refunded"

    with app.state.session_factory() as db:
        inv = db.scalar(select(Inventory).where(Inventory.product_id == kbd_id))
        assert inv is not None and inv.on_hand == 25
        assert get_on_hand_ledger_sum(db, kbd_id) == 25
