"""Public seeded-fault catalog referenced strictly by opaque identifiers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class FaultSpec:
    fault_id: str
    rel_path: str
    target_snippet: str
    mutated_snippet: str
    linked_tests: tuple[str, ...]
    expected_failure_substrings: tuple[str, ...]
    default_test_targets: tuple[str, ...]


FAULT_CATALOG: tuple[FaultSpec, ...] = (
    FaultSpec(
        fault_id="FT-01",
        rel_path="app/services/pricing_service.py",
        target_snippet=(
            "    tax_minor = apply_basis_points(taxable_minor, active_settings.demo_tax_rate_bp)"
        ),
        mutated_snippet=(
            "    tax_minor = apply_basis_points(subtotal_minor, active_settings.demo_tax_rate_bp)"
        ),
        linked_tests=(
            "tests/unit/test_pricing_and_coupon_boundaries.py::test_tax_and_free_shipping_apply_to_discounted_subtotal",
            "tests/unit/test_pricing.py::test_pricing_below_and_above_free_shipping_threshold",
        ),
        expected_failure_substrings=("tax_minor", "8100", "18000"),
        default_test_targets=(
            "tests/unit/test_pricing_and_coupon_boundaries.py",
            "tests/unit/test_pricing.py",
        ),
    ),
    FaultSpec(
        fault_id="FT-02",
        rel_path="app/services/coupon_service.py",
        target_snippet="    if coupon.ends_at is not None and now >= coupon.ends_at:",
        mutated_snippet="    if coupon.ends_at is not None and now > coupon.ends_at:",
        linked_tests=(
            "tests/unit/test_pricing_and_coupon_boundaries.py::test_coupon_clock_and_min_order_exact_boundaries",
            "tests/sql/test_coupon_service.py::test_coupon_time_window_min_order_and_limits",
        ),
        expected_failure_substrings=("DID NOT RAISE", "AppError", "COUPON_EXPIRED"),
        default_test_targets=(
            "tests/unit/test_pricing_and_coupon_boundaries.py",
            "tests/sql/test_coupon_service.py",
        ),
    ),
    FaultSpec(
        fault_id="FT-03",
        rel_path="app/services/inventory_service.py",
        target_snippet=(
            "    db.add(\n"
            "        StockMovement(\n"
            "            product_id=product_id,\n"
            "            order_id=None,\n"
            "            reason=StockMovementReason.ADJUSTMENT.value,\n"
            "            quantity_delta=quantity_delta,\n"
            "            note=note,\n"
            "            created_at=now,\n"
            "        )\n"
            "    )\n"
            "    db.commit()"
        ),
        mutated_snippet="    db.commit()",
        linked_tests=(
            "tests/sql/test_inventory_service.py::test_reserve_release_sale_return_and_ledger_invariant",
            "tests/api/test_admin_inventory.py::test_admin_adjust_inventory_rbac_csrf_and_bounds",
        ),
        expected_failure_substrings=("get_on_hand_ledger_sum",),
        default_test_targets=(
            "tests/sql/test_inventory_service.py",
            "tests/api/test_admin_inventory.py",
        ),
    ),
    FaultSpec(
        fault_id="FT-04",
        rel_path="app/services/checkout_service.py",
        target_snippet=(
            "    if idem.request_hash != request_hash:\n"
            "        raise AppError(\n"
            '            "Idempotency-Key was already used with a different request payload.",\n'
            '            code="IDEMPOTENCY_KEY_CONFLICT",\n'
            "            status_code=409,\n"
            "        )"
        ),
        mutated_snippet="    _ = request_hash",
        linked_tests=(
            "tests/api/test_checkout.py::test_checkout_happy_path_idempotency_and_user_isolation",
        ),
        expected_failure_substrings=("409", "201", "IDEMPOTENCY_KEY_CONFLICT"),
        default_test_targets=("tests/api/test_checkout.py",),
    ),
    FaultSpec(
        fault_id="FT-05",
        rel_path="app/services/refund_service.py",
        target_snippet=(
            "                for item in _load_sorted_order_items(tx2, order_id):\n"
            "                    restore_return(\n"
            "                        tx2,\n"
            "                        clock,\n"
            "                        product_id=item.product_id,\n"
            "                        quantity=item.quantity,\n"
            "                        order_id=order_id,\n"
            '                        note=f"Refund {order.order_number}",\n'
            "                        commit=False,\n"
            "                    )"
        ),
        mutated_snippet="                _ = _load_sorted_order_items(tx2, order_id)",
        linked_tests=(
            "tests/api/test_refunds_and_cancel.py::test_admin_refund_rbac_attempts_idempotency_and_max_attempts",
            "tests/api/test_full_lifecycle.py::test_full_backend_lifecycle_and_global_invariants",
        ),
        expected_failure_substrings=("get_on_hand_ledger_sum", "on_hand"),
        default_test_targets=(
            "tests/api/test_refunds_and_cancel.py",
            "tests/api/test_full_lifecycle.py",
        ),
    ),
    FaultSpec(
        fault_id="FT-06",
        rel_path="app/api/deps.py",
        target_snippet=(
            "            or not constant_time_equals(csrf_cookie, csrf_header)\n"
            "            or not constant_time_equals(auth_session.csrf_token, csrf_header)"
        ),
        mutated_snippet="            or not constant_time_equals(csrf_cookie, csrf_header)",
        linked_tests=(
            "tests/api/test_security_rbac_csrf_matrix.py::test_dynamic_unsafe_routes_enforce_authentication_and_csrf",
        ),
        expected_failure_substrings=("forged_both.status_code == 403", "403"),
        default_test_targets=("tests/api/test_security_rbac_csrf_matrix.py",),
    ),
    FaultSpec(
        fault_id="FT-07",
        rel_path="app/services/auth_service.py",
        target_snippet=(
            "        if user.failed_login_attempts >= settings.max_failed_login_attempts:"
        ),
        mutated_snippet=(
            "        if user.failed_login_attempts > settings.max_failed_login_attempts:"
        ),
        linked_tests=(
            "tests/api/test_auth.py::test_login_errors_are_non_enumerating_and_lockout_enforced",
            "tests/api/test_security_rbac_csrf_matrix.py::test_horizontal_order_isolation_and_exact_lockout_boundary",
        ),
        expected_failure_substrings=(
            "locked_res.status_code == 401",
            "still_locked.status_code == 401",
        ),
        default_test_targets=(
            "tests/api/test_auth.py",
            "tests/api/test_security_rbac_csrf_matrix.py",
        ),
    ),
    FaultSpec(
        fault_id="FT-08",
        rel_path="app/web/templating.py",
        target_snippet=(
            '    if not trimmed or not trimmed.startswith("/") or trimmed.startswith("//"):\n'
            "        return default\n"
            '    if "\\\\" in trimmed or any(ch in trimmed for ch in ("\\r", "\\n", "\\t")):\n'
            "        return default\n"
            "    parsed = urlsplit(trimmed)\n"
            "    if parsed.scheme or parsed.netloc:"
        ),
        mutated_snippet=(
            '    if not trimmed or not trimmed.startswith("/"):\n'
            "        return default\n"
            '    if "\\\\" in trimmed or any(ch in trimmed for ch in ("\\r", "\\n", "\\t")):\n'
            "        return default\n"
            "    parsed = urlsplit(trimmed)\n"
            "    if parsed.scheme:"
        ),
        linked_tests=(
            "tests/unit/test_templating.py::test_sanitize_next_path_blocks_open_redirects",
            "tests/api/test_storefront.py::test_auth_redirects_safe_next_guardrail_and_authenticated_shopper_views",
        ),
        expected_failure_substrings=("evil.example.com", 'data-next="/"'),
        default_test_targets=(
            "tests/unit/test_templating.py",
            "tests/api/test_storefront.py",
        ),
    ),
)

FAULTS_BY_ID: dict[str, FaultSpec] = {spec.fault_id: spec for spec in FAULT_CATALOG}
