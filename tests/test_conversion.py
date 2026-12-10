from datetime import date
from decimal import Decimal

import pytest

from expenses.conversion import Rate, get_rate, split_eur


def test_historical_rate_and_split():
    def request(method, path, payload=None):
        assert '2026-11-09' in path
        return {'base': 'USD', 'quote': 'EUR', 'date': '2026-11-06', 'rate': Decimal('0.027')}
    rate = get_rate('USD', date(2026, 11, 9), request=request)
    assert rate.effective_date == date(2026, 11, 6)
    assert split_eur(Decimal('130'), rate, True) == (Decimal('1.75'), Decimal('1.75'))
    assert split_eur(Decimal('130'), rate, False) == (Decimal('3.50'), Decimal('0'))


def test_eur_without_network_and_bad_rates():
    assert get_rate('EUR', date(2026, 11, 9)).eur_per_unit == 1
    for day, rate in [('2026-11-10', '0.027'), ('2026-10-01', '0.027'), ('2026-11-09', '-1')]:
        with pytest.raises(ValueError):
            get_rate('USD', date(2026, 11, 9), request=lambda *args: {'base':'USD','quote':'EUR','date':day,'rate':Decimal(rate)})


@pytest.mark.parametrize(('amount','expected'), [('1.73','1.75'),('1.46','1.45'),('1.20','1.20'),('1.33','1.35'),('1.24','1.25'),('1.25','1.25'),('1.75','1.75'),('0.0249','0.00'),('0.025','0.05')])
def test_rounds_eur_to_nearest_five_cents_without_double_rounding(amount, expected):
    rate = get_rate('EUR', date(2026,11,10))
    assert split_eur(Decimal(amount), rate, False) == (Decimal(expected), Decimal('0'))


def test_shared_expense_rounds_each_half_after_conversion():
    rate = Rate('USD',date(2026,11,9),date(2026,11,9),Decimal('0.026677'))
    assert split_eur(Decimal('130'),rate,True) == (Decimal('1.75'),Decimal('1.75'))
