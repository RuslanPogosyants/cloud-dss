"""Initial Cloud-DSS PostgreSQL schema with Transactional Outbox and CQRS analytics views.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-02 23:20:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.Text(), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("default_normalization", sa.Text(), nullable=False),
        sa.Column("default_mode", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "server_configurations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("region", sa.Text(), nullable=False),
        sa.Column("is_fz152_compliant", sa.Boolean(), nullable=False),
        sa.Column("monthly_cost_rub", sa.Float(), nullable=False),
        sa.Column("vcpu", sa.Integer(), nullable=False),
        sa.Column("ram_gb", sa.Integer(), nullable=False),
        sa.Column("nvme_gb", sa.Integer(), nullable=False),
        sa.Column("sla_percent", sa.Float(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("network_gbps", sa.Float(), nullable=False),
        sa.Column("security_score", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "decision_scenarios",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("goals_json", postgresql.JSONB(), nullable=False),
        sa.Column("hard_constraints_json", postgresql.JSONB(), nullable=False),
        sa.Column("settings_json", postgresql.JSONB(), nullable=False),
        sa.Column("is_stale", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("stale_reason", sa.Text(), nullable=True),
        sa.Column("latest_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_decision_scenarios_owner_id", "decision_scenarios", ["owner_id"])

    op.create_table(
        "optimization_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "scenario_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("decision_scenarios.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("normalization", sa.Text(), nullable=False),
        sa.Column("alpha", sa.Float(), nullable=False),
        sa.Column("lambda_value", sa.Float(), nullable=True),
        sa.Column("lp_relaxation_lambda", sa.Float(), nullable=True),
        sa.Column("integrality_gap", sa.Float(), nullable=True),
        sa.Column("is_pareto_restored", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("input_snapshot_json", postgresql.JSONB(), nullable=False),
        sa.Column("selected_nodes_json", postgresql.JSONB(), nullable=False),
        sa.Column("achieved_criteria_json", postgresql.JSONB(), nullable=False),
        sa.Column("deviations_json", postgresql.JSONB(), nullable=False),
        sa.Column("ranking_json", postgresql.JSONB(), nullable=False),
        sa.Column("payoff_table_json", postgresql.JSONB(), nullable=True),
        sa.Column("warnings_json", postgresql.JSONB(), nullable=False),
        sa.Column("solve_time_ms", sa.Float(), nullable=False),
        sa.Column("correlation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "optimization_run_servers",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("optimization_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "server_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("server_configurations.id"),
            nullable=False,
        ),
        sa.Column("server_version", sa.Integer(), nullable=False),
        sa.Column("node_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("run_id", "server_id"),
    )
    op.create_index("ix_optimization_run_servers_server_id", "optimization_run_servers", ["server_id"])

    op.create_table(
        "run_analytics_views",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("optimization_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("romero_frontier_json", postgresql.JSONB(), nullable=True),
        sa.Column("weight_sensitivity_json", postgresql.JSONB(), nullable=True),
        sa.Column("method_benchmark_json", postgresql.JSONB(), nullable=True),
        sa.Column("infeasibility_suggestions_json", postgresql.JSONB(), nullable=True),
        sa.Column("pareto_delta_json", postgresql.JSONB(), nullable=True),
        sa.Column("error_text", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "outbox_events",
        sa.Column("seq_id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("aggregate_type", sa.Text(), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("correlation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("causation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_events_status_seq_id", "outbox_events", ["status", "seq_id"])

    op.create_table(
        "processed_events",
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consumer_group", sa.Text(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("event_id", "consumer_group"),
    )


def downgrade() -> None:
    op.drop_table("processed_events")
    op.drop_index("ix_outbox_events_status_seq_id", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_table("run_analytics_views")
    op.drop_index("ix_optimization_run_servers_server_id", table_name="optimization_run_servers")
    op.drop_table("optimization_run_servers")
    op.drop_table("optimization_runs")
    op.drop_index("ix_decision_scenarios_owner_id", table_name="decision_scenarios")
    op.drop_table("decision_scenarios")
    op.drop_table("server_configurations")
    op.drop_table("users")
