"""LAB7: rozliczenie kaucji po przeglądzie hulajnogi (czysta funkcja, bez sieci i bez stanu).

Zasady (zgodne z warunkami polis ZGON: "udział własny do wysokości kaucji"):

1. Szkoda (koszt naprawy wyceniony przez serwis przy przeglądzie):
   - klient pokrywa ją z kaucji do wysokości kaucji (udział własny),
   - nadwyżkę ponad kaucję pokrywa ubezpieczyciel, najwyżej do limitu polisy,
   - to, co przekracza limit polisy, zostaje do dopłaty przez klienta.
2. Przetrzymanie: każdy rozpoczęty dzień po terminie kosztuje 1,5 × stawka dzienna wypożyczenia.
3. Kaucja pokrywa udział własny, nadwyżkę ponad limit i opłatę za przetrzymanie; reszta kaucji
   wraca do klienta, a to, czego kaucja nie pokryła, jest dopłatą (`amount_due`).

Przykład (polisa Komfort, kategoria A: kaucja 200 zł, limit 5000 zł, stawka 90 zł/dzień):
    naprawa 650 zł, 1 dzień spóźnienia
    udział własny 200, ZGON 450, opłata za przetrzymanie 135
    potrącenie z kaucji 200, zwrot 0, dopłata 135
"""
from app.models import Settlement

LATE_FEE_MULTIPLIER = 1.5


def _money(value: float) -> float:
    return round(value + 0.0, 2)


def settle(*, deposit: float, max_coverage: float, daily_rate: float, repair_cost: float, late_days: int) -> Settlement:
    if min(deposit, max_coverage, daily_rate, repair_cost) < 0 or late_days < 0:
        raise ValueError("Settlement inputs must not be negative")
    customer_damage_share = min(repair_cost, deposit)
    insurer_payout = min(repair_cost - customer_damage_share, max_coverage)
    uncovered_damage = repair_cost - customer_damage_share - insurer_payout
    late_fee = late_days * daily_rate * LATE_FEE_MULTIPLIER
    charges = customer_damage_share + uncovered_damage + late_fee
    deposit_deducted = min(charges, deposit)
    return Settlement(
        repair_cost=_money(repair_cost),
        late_days=late_days,
        late_fee=_money(late_fee),
        customer_damage_share=_money(customer_damage_share),
        insurer_payout=_money(insurer_payout),
        uncovered_damage=_money(uncovered_damage),
        deposit_deducted=_money(deposit_deducted),
        deposit_refund=_money(deposit - deposit_deducted),
        amount_due=_money(charges - deposit_deducted),
    )


def deposit_status_after(deposit: float, settlement: Settlement) -> str:
    if settlement.deposit_refund >= deposit:
        return "returned"
    if settlement.deposit_refund <= 0:
        return "retained"
    return "partially_returned"
