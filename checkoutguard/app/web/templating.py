"""Jinja2 environment, INR paise formatting filter, and safe redirect validation."""

from pathlib import Path
from urllib.parse import urlsplit

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.money import minor_to_decimal

APP_DIR = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"


def format_inr(minor: int) -> str:
    """Format integer minor units (INR paise) as ``₹X,XXX.XX`` without using floats."""
    if isinstance(minor, bool) or not isinstance(minor, int):
        raise TypeError(f"minor must be an int, got {type(minor).__name__}")
    if minor < 0:
        return f"-₹{minor_to_decimal(-minor):,.2f}"
    return f"₹{minor_to_decimal(minor):,.2f}"


def sanitize_next_path(next_url: str | None, *, default: str = "/") -> str:
    """Allow only relative same-origin paths starting with ``/`` and not ``//``."""
    if next_url is None:
        return default
    trimmed = next_url.strip()
    if not trimmed or not trimmed.startswith("/") or trimmed.startswith("//"):
        return default
    if "\\" in trimmed or any(ch in trimmed for ch in ("\r", "\n", "\t")):
        return default
    parsed = urlsplit(trimmed)
    if parsed.scheme or parsed.netloc:
        return default
    return trimmed


def create_templates() -> Jinja2Templates:
    """Create Jinja2Templates with explicit HTML autoescaping and ``inr`` filter."""
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "htm", "xml"]),
    )
    env.filters["inr"] = format_inr
    return Jinja2Templates(env=env)


templates = create_templates()
