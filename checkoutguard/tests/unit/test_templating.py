import pytest

from app.web.templating import STATIC_DIR, create_templates, format_inr, sanitize_next_path

pytestmark = [
    pytest.mark.severity("critical"),
    pytest.mark.area("storefront"),
    pytest.mark.flow("browse"),
]


def test_format_inr_from_integer_paise() -> None:
    assert format_inr(0) == "₹0.00"
    assert format_inr(5) == "₹0.05"
    assert format_inr(99) == "₹0.99"
    assert format_inr(100) == "₹1.00"
    assert format_inr(79_900) == "₹799.00"
    assert format_inr(499_900) == "₹4,999.00"
    assert format_inr(12_345_678) == "₹123,456.78"
    assert format_inr(-15_980) == "-₹159.80"

    with pytest.raises(TypeError):
        format_inr(19.99)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        format_inr(True)  # type: ignore[arg-type]


def test_sanitize_next_path_blocks_open_redirects() -> None:
    assert sanitize_next_path("/cart") == "/cart"
    assert sanitize_next_path("  /orders/42?view=full  ") == "/orders/42?view=full"
    assert sanitize_next_path(None) == "/"
    assert sanitize_next_path("") == "/"
    assert sanitize_next_path("//evil.example.com/phish") == "/"
    assert sanitize_next_path("https://evil.example.com/phish") == "/"
    assert sanitize_next_path("javascript:alert(1)") == "/"
    assert sanitize_next_path("/\\evil.example.com") == "/"
    assert sanitize_next_path("/cart\r\nX-Injected: 1") == "/"
    assert sanitize_next_path("relative/no-leading-slash") == "/"


def test_jinja_autoescape_and_storefront_js_no_inner_html() -> None:
    tmpl = create_templates()
    assert tmpl.env.autoescape is True or callable(tmpl.env.autoescape)
    rendered = tmpl.env.get_template("error.html").render(
        request=None,
        current_user=None,
        nav_cart_count=0,
        csrf_cookie_name="cg_csrf",
        csrf_header_name="X-CSRF-Token",
        status_code=400,
        error_title="<script>alert(1)</script>",
        error_message="<b>unsafe</b>",
    )
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;b&gt;unsafe&lt;/b&gt;" in rendered

    js_source = (STATIC_DIR / "storefront.js").read_text(encoding="utf-8")
    assert ".innerHTML" not in js_source
