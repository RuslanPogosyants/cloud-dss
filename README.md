# Cloud-DSS

Веб-сервис поддержки принятия решений для подбора облачной инфраструктуры и синтеза кластера серверов на основе **чебышёвского целевого программирования** (`Chebyshev Goal Programming`, алгоритм № 11).

Курсовой проект по дисциплине «Системы поддержки принятия решений» (СПбГЭТУ «ЛЭТИ», магистратура 09.04.02, гр. 2378).

## Постановка задачи

Каждая конфигурация сервера $i \in \mathcal{I}$ описывается 8 критериями:

1. `monthly_cost_rub` (`<=`, `SUM`) — ежемесячная стоимость кластера;
2. `vcpu` (`>=`, `SUM`) — суммарное число ядер;
3. `ram_gb` (`>=`, `SUM`) — суммарный объём RAM;
4. `nvme_gb` (`>=`, `SUM`) — суммарный объём NVMe;
5. `annual_downtime_min` (`<=`, `MAX`) — годовой простой кластера, вычисляемый из SLA как $D_i = 525\,600 \cdot (1 - \text{SLA}_i / 100)$;
6. `latency_ms` (`<=`, `MAX`) — максимальная сетевая задержка по нодам;
7. `network_gbps` (`>=`, `SUM`) — суммарная пропускная способность сети;
8. `security_score` (`>=`, `MIN`) — минимальный уровень ИБ по выбранным нодам.

Для каждого критерия задаётся целевое значение $b_k$, нормированный вес $w_k > 0$ ($\sum w_k = 1$) и делитель нормализации $N_k > 0$:

$$f_k(x) + n_k - p_k = b_k, \qquad n_k, p_k \ge 0, \qquad z_k = w_k \frac{u_k}{N_k}$$

Решатель (`Pyomo` + `appsi_highs`) решает задачу Extended Goal Programming:

$$\min \; (1 - \alpha)\,\lambda + \alpha \cdot \frac{1}{m}\sum_{k=1}^{m} z_k \qquad \text{при } z_k \le \lambda, \;\; \lambda \ge 0$$

- при $\alpha = 0$ — классическое чебышёвское ЦП ($L_\infty$) с 3-фазным восстановлением Парето (Tamiz–Jones–Romero);
- при $\alpha = 1$ — взвешенное ЦП ($L_1$);
- поддерживаются 3 схемы нормализации (`payoff_table`, `percentage_target`, `catalog_range`), два режима расчёта (`cluster_synthesis` и `discrete_selection`), независимая доменная верификация решения (`domain/services/verifier.py`) и диагностика несовместности (`Phase-0 Elastic Relaxation`).

## Архитектура

Проект построен в стиле **DDD + Event-Driven Architecture** (по паттернам H. Percival & B. Gregory):

- `src/cloud_dss/domain/` — агрегаты (`ServerConfiguration`, `OptimizationScenario`, `User`), value objects, доменные события, команды, порты и верификатор;
- `src/cloud_dss/service_layer/` — `MessageBus`, `AbstractUnitOfWork`, `SqlAlchemyUnitOfWork`, обработчики команд/событий и CQRS-представления;
- `src/cloud_dss/adapters/` — SQLAlchemy Core data mapper, репозитории, решатель `PyomoChebyshevSolver`, аналитика (кривая Romero, чувствительность весов), Redis-кеш и Redis Streams;
- `src/cloud_dss/entrypoints/` — FastAPI REST API (`api/`), веб-интерфейс на Plotly (`web/`), `outbox_relay.py`, асинхронный воркер (`worker.py`) и CLI-сидер каталога (`seed.py`).

Изменения агрегатов и события записываются в `outbox_events` в одной транзакции PostgreSQL, доставляются релеем в Redis Streams (`dss:events`) и обрабатываются воркером (фоновая аналитика, сброс версионированного кеша, пометка устаревших сценариев `is_stale` и уведомления в UI через SSE).

## Запуск через Docker Compose

```bash
docker compose up --build -d
docker compose ps
```

После запуска (`postgres`, `redis`, `api`, `worker` в статусе `healthy`):

- Веб-интерфейс: `http://localhost:8000/`
- Healthcheck: `http://localhost:8000/health`
- Метрики Prometheus: `http://localhost:8000/metrics`

Демо-учётные записи (при `SEED_DEMO_USERS=true`):

| Роль | Email | Пароль |
|---|---|---|
| Аналитик | `analyst@cloud-dss.local` | `AnalystPassword123!` |
| Администратор | `admin@cloud-dss.local` | `AdminPassword123!` |

## Локальная разработка и тесты

Требуется Python 3.12 и `uv`:

```bash
uv sync
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src
uv run pytest tests/unit
```

Для интеграционных и E2E-тестов нужны запущенные PostgreSQL и Redis:

```bash
uv run pytest tests/integration
uv run pytest tests/e2e
```
