from . import pricing

TAX_RATE = 0.08


def add_tax(amount):
    return amount * (1 + TAX_RATE)


def discounted_tax(amount):
    return pricing.apply_discount(add_tax(amount), 0.5)
