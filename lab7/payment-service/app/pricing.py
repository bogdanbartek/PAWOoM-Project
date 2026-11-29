"""LAB7: cennik wypożyczeń - cena = liczba dni × stawka dzienna kategorii hulajnogi.

Kategoria należy do hulajnogi (SCOOTER-SERVICE), cennik do usługi płatności.
"""

DAILY_RATES: dict[str, float] = {"S": 120.0, "A": 90.0, "B": 60.0, "C": 40.0}  # zł za dzień
MIN_RENTAL_DAYS = 1
MAX_RENTAL_DAYS = 30


class UnknownCategoryError(LookupError):
    """Hulajnoga ma kategorię, której nie ma w cenniku (błąd kontraktu z flotą -> 502)."""


def daily_rate(category: str) -> float:
    try:
        return DAILY_RATES[category]
    except KeyError as exc:
        raise UnknownCategoryError(category) from exc


def quote(category: str, rental_days: int) -> float:
    return round(daily_rate(category) * rental_days, 2)
