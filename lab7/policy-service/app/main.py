"""Policy Service (LAB7) - katalog polis zewnętrznego ubezpieczyciela.

Właściciel danych: polisy (warunki ubezpieczenia, stawka składki, kaucje dla kategorii
hulajnóg, objęte kategorie, limit odszkodowania).

Usługa nie zależy od innych usług (brak wywołań HTTP i RabbitMQ). Korzysta z niej
INSURANCE-SERVICE: przy zawieraniu ubezpieczenia pobiera wycenę `GET /policies/{id}/quote`.
Katalog leży w SQLite (storage.py): polisy dodane albo wycofane przez ubezpieczyciela
przetrwają restart usługi.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request

from app.catalog import initial_policies
from app.eureka import create_eureka_client
from app.models import Category, Policy, PolicyCreate, Quote
from app.storage import Database, Table

SERVICE_NAME = "Policy Service"
EUREKA_APP_NAME = "POLICY-SERVICE"
DEFAULT_PORT = 8105


def create_app(eureka_client=None, database_path: str | None = None) -> FastAPI:
    """Fabryka aplikacji. Testy podają zamiennik klienta Eureka."""
    registry = eureka_client if eureka_client is not None else create_eureka_client(
        EUREKA_APP_NAME, DEFAULT_PORT
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Katalog w SQLite; przy pierwszym starcie wypełniony polisami startowymi ubezpieczyciela.
        db = Database(database_path)
        app.state.db = db
        app.state.policies = Table(db, "policies", Policy)
        if not len(app.state.policies):
            for policy in initial_policies().values():
                app.state.policies[policy.id] = policy
        else:
            # Baza na wolumenie przeżywa aktualizację: polisom startowym (to samo id i nazwa)
            # dociągamy limit odszkodowania z katalogu.
            for seed in initial_policies().values():
                current = app.state.policies.get(seed.id)
                if current and current.name == seed.name and current.max_coverage_pln != seed.max_coverage_pln:
                    app.state.policies[seed.id] = current.model_copy(update={"max_coverage_pln": seed.max_coverage_pln})
        app.state.eureka_client = registry
        await registry.start()
        try:
            yield
        finally:
            try:
                await registry.stop()
            finally:
                db.close()

    app = FastAPI(
        title=SERVICE_NAME,
        description="Student microservice: insurance policy catalogue of an external insurer",
        version="0.7.1",
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    @app.get("/policies", response_model=list[Policy])
    async def list_policies(
        request: Request, category: Category | None = None, active: bool | None = None
    ) -> list[Policy]:
        """Filtry: ?category=A (polisy obejmujące kategorię), ?active=true."""
        policies = sorted(request.app.state.policies.values(), key=lambda p: p.id)
        if category is not None:
            policies = [p for p in policies if category in p.covered_categories]
        if active is not None:
            policies = [p for p in policies if p.active == active]
        return policies

    @app.get("/policies/{policy_id}", response_model=Policy)
    async def get_policy(policy_id: int, request: Request) -> Policy:
        return _get_or_404(request, policy_id)

    @app.get("/policies/{policy_id}/quote", response_model=Quote)
    async def quote(
        policy_id: int,
        request: Request,
        category: Category,
        amount: float = Query(gt=0, le=1_000_000),
    ) -> Quote:
        """Składka i kaucja dla wypożyczenia o danej kwocie i kategorii hulajnogi."""
        policy = _get_or_404(request, policy_id)
        if not policy.active:
            raise HTTPException(status_code=409, detail="Policy is not active")
        if category not in policy.covered_categories:
            raise HTTPException(
                status_code=409, detail=f"Policy does not cover scooter category {category}"
            )
        return Quote(
            policy_id=policy.id,
            policy_name=policy.name,
            provider=policy.provider,
            category=category,
            amount=amount,
            rate_percent=policy.rate_percent,
            premium=round(amount * policy.rate_percent / 100, 2),
            deposit=getattr(policy.deposits, category),
            max_coverage_pln=policy.max_coverage_pln,
        )

    @app.post("/policies", response_model=Policy, status_code=201)
    async def create_policy(data: PolicyCreate, request: Request) -> Policy:
        policies = request.app.state.policies
        policy = Policy(**data.model_dump())
        with request.app.state.db.transaction():
            if data.id in policies:
                raise HTTPException(status_code=409, detail="Policy with this ID already exists")
            policies[policy.id] = policy
        return policy

    @app.post("/policies/{policy_id}/deactivate", response_model=Policy)
    async def deactivate_policy(policy_id: int, request: Request) -> Policy:
        """Ubezpieczyciel wycofuje polisę: nie da się jej już wybrać, zawarte umowy zostają."""
        policy = _get_or_404(request, policy_id)
        if not policy.active:
            raise HTTPException(status_code=409, detail="Policy is already inactive")
        updated = policy.model_copy(update={"active": False})
        request.app.state.policies[policy_id] = updated
        return updated

    return app


def _get_or_404(request: Request, policy_id: int) -> Policy:
    policy = request.app.state.policies.get(policy_id)
    if policy is None:
        raise HTTPException(status_code=404, detail="Policy not found")
    return policy


app = create_app()
