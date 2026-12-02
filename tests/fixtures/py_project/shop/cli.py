import shop.cart as cart_mod
from shop import total_price


def main():
    cart = cart_mod.Cart()
    cart.add(10)
    cart.total_with_promo()
    return total_price([1, 2, 3])


if __name__ == "__main__":
    main()
