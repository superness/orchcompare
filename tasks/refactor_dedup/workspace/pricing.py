"""Pricing with discounts + tax. NOTE: heavily duplicated on purpose."""

TAX_RATE = 0.10


def price_regular(base):
    # apply discount
    discount = 0.0
    discounted = base * (1 - discount)
    # add tax
    taxed = discounted * (1 + TAX_RATE)
    # round to cents
    cents = round(taxed * 100)
    return cents / 100


def price_member(base):
    # apply discount
    discount = 0.10
    discounted = base * (1 - discount)
    # add tax
    taxed = discounted * (1 + TAX_RATE)
    # round to cents
    cents = round(taxed * 100)
    return cents / 100


def price_vip(base):
    # apply discount
    discount = 0.25
    discounted = base * (1 - discount)
    # add tax
    taxed = discounted * (1 + TAX_RATE)
    # round to cents
    cents = round(taxed * 100)
    return cents / 100
