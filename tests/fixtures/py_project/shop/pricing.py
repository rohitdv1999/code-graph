from .tax import add_tax as with_tax


def apply_discount(amount, rate):
    return amount * (1 - rate)


def total_price(items, rate=0.0):
    subtotal = sum(items)
    return with_tax(apply_discount(subtotal, rate))
