"""SQLAlchemy Core table definitions (no imperative ORM mapping on domain dataclasses)."""

from __future__ import annotations

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import MetaData
from sqlalchemy import PrimaryKeyConstraint
from sqlalchemy import Table
from sqlalchemy import Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

metadata = MetaData()

users_table = Table(
    "users",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("email", Text, nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("full_name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("default_normalization", Text, nullable=False),
    Column("default_mode", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

server_configurations_table = Table(
    "server_configurations",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("provider", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("region", Text, nullable=False),
    Column("is_fz152_compliant", Boolean, nullable=False),
    Column("monthly_cost_rub", Float, nullable=False),
    Column("vcpu", Integer, nullable=False),
    Column("ram_gb", Integer, nullable=False),
    Column("nvme_gb", Integer, nullable=False),
    Column("sla_percent", Float, nullable=False),
    Column("latency_ms", Float, nullable=False),
    Column("network_gbps", Float, nullable=False),
    Column("security_score", Integer, nullable=False),
    Column("is_active", Boolean, nullable=False, default=True),
    Column("version_number", Integer, nullable=False, default=1),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

decision_scenarios_table = Table(
    "decision_scenarios",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column("owner_id", PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("title", Text, nullable=False),
    Column("description", Text, nullable=False),
    Column("goals_json", JSONB, nullable=False),
    Column("hard_constraints_json", JSONB, nullable=False),
    Column("settings_json", JSONB, nullable=False),
    Column("is_stale", Boolean, nullable=False, default=False),
    Column("stale_reason", Text, nullable=True),
    Column("latest_run_id", PG_UUID(as_uuid=True), nullable=True),
    Column("version_number", Integer, nullable=False, default=1),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Index("ix_decision_scenarios_owner_id", "owner_id"),
)

optimization_runs_table = Table(
    "optimization_runs",
    metadata,
    Column("id", PG_UUID(as_uuid=True), primary_key=True),
    Column(
        "scenario_id",
        PG_UUID(as_uuid=True),
        ForeignKey("decision_scenarios.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("owner_id", PG_UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("status", Text, nullable=False),
    Column("mode", Text, nullable=False),
    Column("normalization", Text, nullable=False),
    Column("alpha", Float, nullable=False),
    Column("lambda_value", Float, nullable=True),
    Column("lp_relaxation_lambda", Float, nullable=True),
    Column("integrality_gap", Float, nullable=True),
    Column("is_pareto_restored", Boolean, nullable=False, default=False),
    Column("input_snapshot_json", JSONB, nullable=False),
    Column("selected_nodes_json", JSONB, nullable=False),
    Column("achieved_criteria_json", JSONB, nullable=False),
    Column("deviations_json", JSONB, nullable=False),
    Column("ranking_json", JSONB, nullable=False),
    Column("payoff_table_json", JSONB, nullable=True),
    Column("warnings_json", JSONB, nullable=False),
    Column("solve_time_ms", Float, nullable=False),
    Column("correlation_id", PG_UUID(as_uuid=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

optimization_run_servers_table = Table(
    "optimization_run_servers",
    metadata,
    Column(
        "run_id",
        PG_UUID(as_uuid=True),
        ForeignKey("optimization_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "server_id",
        PG_UUID(as_uuid=True),
        ForeignKey("server_configurations.id"),
        nullable=False,
    ),
    Column("server_version", Integer, nullable=False),
    Column("node_count", Integer, nullable=False),
    PrimaryKeyConstraint("run_id", "server_id"),
    Index("ix_optimization_run_servers_server_id", "server_id"),
)

run_analytics_views_table = Table(
    "run_analytics_views",
    metadata,
    Column(
        "run_id",
        PG_UUID(as_uuid=True),
        ForeignKey("optimization_runs.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("status", Text, nullable=False),
    Column("romero_frontier_json", JSONB, nullable=True),
    Column("weight_sensitivity_json", JSONB, nullable=True),
    Column("method_benchmark_json", JSONB, nullable=True),
    Column("infeasibility_suggestions_json", JSONB, nullable=True),
    Column("pareto_delta_json", JSONB, nullable=True),
    Column("error_text", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

outbox_events_table = Table(
    "outbox_events",
    metadata,
    Column("seq_id", BigInteger, Identity(always=False), primary_key=True),
    Column("event_id", PG_UUID(as_uuid=True), nullable=False, unique=True),
    Column("event_type", Text, nullable=False),
    Column("aggregate_type", Text, nullable=False),
    Column("aggregate_id", PG_UUID(as_uuid=True), nullable=False),
    Column("owner_id", PG_UUID(as_uuid=True), nullable=True),
    Column("correlation_id", PG_UUID(as_uuid=True), nullable=False),
    Column("causation_id", PG_UUID(as_uuid=True), nullable=True),
    Column("payload_json", JSONB, nullable=False),
    Column("status", Text, nullable=False, default="pending"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Index("ix_outbox_events_status_seq_id", "status", "seq_id"),
)

processed_events_table = Table(
    "processed_events",
    metadata,
    Column("event_id", PG_UUID(as_uuid=True), nullable=False),
    Column("consumer_group", Text, nullable=False),
    Column("processed_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("event_id", "consumer_group"),
)
