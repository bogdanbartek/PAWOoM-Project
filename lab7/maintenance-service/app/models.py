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

    Przegląd wymaga `result`; przy `damaged` obsługa musi opisać usterkę (`damage_description`).
    """

    result: InspectionResult | None = None
    damage_description: str | None = Field(default=None, max_length=500)


class MaintenanceJob(BaseModel):
    id: int
    scooter_id: int
    description: str
    type: JobType = "repair"
    status: MaintenanceStatus = "pending"
    # Wynik przeglądu (tylko inspection) i opis usterki wpisany przez obsługę (tylko damaged).
    result: InspectionResult | None = None
    damage_description: str | None = None
    # Status hulajnogi po zakończeniu zlecenia, zwrócony przez flotę (np. maintenance).
    scooter_status_after: str | None = None
    # Zdarzenie ScooterReturned, z którego powstał przegląd (idempotencja).
    source_event_id: str | None = None
    # Zlecenie, z którego powstał automatyczny serwis po przeglądzie.
    follow_up_of: int | None = None


class MaintenanceDetails(BaseModel):
    job: MaintenanceJob
    # Aktualne dane hulajnogi pobrane z SCOOTER-SERVICE w chwili żądania (nie kopia).
    scooter: dict
