"""Modele Pydantic (kontrakt API) usługi serwisowej.

LAB7: typy zleceń - przegląd po zwrocie (inspection, tworzony automatycznie ze zdarzenia
ScooterReturned), serwis (service, m.in. okresowy) i naprawa (repair).
"""
from typing import Literal

from pydantic import BaseModel, Field

MaintenanceStatus = Literal["pending", "in_progress", "completed"]
JobType = Literal["inspection", "service", "repair"]
ManualJobType = Literal["service", "repair"]
InspectionResult = Literal["ok", "damaged"]


class MaintenanceCreate(BaseModel):
    id: int = Field(gt=0)
    # Tylko odniesienie do hulajnogi - jej dane należą do Scooter Rental Service.
    scooter_id: int = Field(gt=0)
    description: str = Field(min_length=1, max_length=500)
    # Przeglądy powstają ze zdarzeń; ręcznie zakłada się serwis albo naprawę.
    type: ManualJobType = "repair"


class MaintenanceComplete(BaseModel):
    """Treść `POST /jobs/{id}/complete`.

    Przegląd wymaga `result`; przy `damaged` obsługa musi opisać usterkę (`damage_description`)
    i wycenić naprawę (`repair_cost`) - od tej kwoty zależy rozliczenie kaucji klienta.
    """

    result: InspectionResult | None = None
    damage_description: str | None = Field(default=None, max_length=500)
    repair_cost: float | None = Field(default=None, gt=0, le=50_000)


class MaintenanceJob(BaseModel):
    id: int
    scooter_id: int
    description: str
    type: JobType = "repair"
    status: MaintenanceStatus = "pending"
    # Wynik przeglądu (tylko inspection) i opis usterki wpisany przez obsługę (tylko damaged).
    result: InspectionResult | None = None
    damage_description: str | None = None
    # LAB7: wycena naprawy z przeglądu (tylko damaged) - podstawa rozliczenia kaucji.
    repair_cost: float | None = None
    # LAB7: wypożyczenie, po którym jest przegląd, i dni spóźnienia ze zdarzenia ScooterReturned.
    payment_id: int | None = None
    late_days: int = 0
    # Status hulajnogi po zakończeniu zlecenia, zwrócony przez flotę (np. maintenance).
    scooter_status_after: str | None = None
    # Zdarzenie ScooterReturned, z którego powstał przegląd (idempotencja).
    source_event_id: str | None = None
    # Zlecenie, z którego powstał automatyczny serwis po przeglądzie.
    follow_up_of: int | None = None
    # Daty (ISO 8601, UTC): kiedy wpłynęło zlecenie i kiedy zakończono serwis (puste dla starszych rekordów).
    created_at: str | None = None
    completed_at: str | None = None


class MaintenanceDetails(BaseModel):
    job: MaintenanceJob
    # Aktualne dane hulajnogi pobrane z SCOOTER-SERVICE w chwili żądania (nie kopia).
    scooter: dict
