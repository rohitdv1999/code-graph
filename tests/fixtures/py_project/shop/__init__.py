"""Tiny shop package used as an indexing fixture."""

from .cart import Cart
from .pricing import total_price

__all__ = ["Cart", "total_price"]
