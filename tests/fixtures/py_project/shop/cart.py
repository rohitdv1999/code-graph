from .pricing import total_price
from .tax import discounted_tax


class Cart:
    def __init__(self):
        self.items = []

    def add(self, price):
        self.items.append(price)
        return self._count()

    def _count(self):
        return len(self.items)

    def total(self, rate=0.0):
        return total_price(self.items, rate)

    def total_with_promo(self):
        return discounted_tax(self.total())
