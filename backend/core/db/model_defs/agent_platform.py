from sqlalchemy import Computed, select
from sqlalchemy.orm import column_property

from ._shared import (
    Base,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    LONGTEXT,
    String,
    Text,
    UniqueConstraint,
    func,
)


class AgentDefinition(Base):
    """全局内置模板或项目覆盖定义。"""

    __tablename__ = "agent_definitions"
    __table_args__ = (
        UniqueConstraint(
            "project_scope_id",
            "agent_key",
            "version",
            name="uq_agent_definition_scope_key_version",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    # NULL 表示全局内置模板；非 NULL 表示项目覆盖定义。
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=True, index=True)
    # 全局作用域归一为 0，使数据库唯一约束也能覆盖 project_id=NULL 的模板。
    project_scope_id = Column(
        Integer, Computed("coalesce(project_id, 0)", persisted=True), nullable=False,
    )
    agent_key = Column(String(120), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=False, default="")
    instructions = Column(Text, nullable=False)
    model = Column(String(120), nullable=False, default="")
    output_schema = Column(JSON, nullable=False, default=dict)
    runtime_config = Column(JSON, nullable=False, default=dict)
    version = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    builtin = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentToolDefinition(Base):
    """工具元数据；真正的处理函数只能从受信任注册表解析。"""

    __tablename__ = "agent_tool_definitions"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "tool_key",
            name="uq_agent_tool_project_key",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    tool_key = Column(String(160), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=False, default="")
    handler_key = Column(String(200), nullable=False)
    input_schema = Column(JSON, nullable=False, default=dict)
    output_schema = Column(JSON, nullable=False, default=dict)
    risk_level = Column(String(20), nullable=False, default="low")
    requires_approval = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    builtin = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentToolBinding(Base):
    """智能体到工具的显式最小权限绑定。"""

    __tablename__ = "agent_tool_bindings"
    __table_args__ = (
        UniqueConstraint(
            "agent_definition_id",
            "tool_definition_id",
            name="uq_agent_tool_binding",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    agent_definition_id = Column(
        Integer,
        ForeignKey("agent_definitions.id"),
        nullable=False,
        index=True,
    )
    tool_definition_id = Column(
        Integer,
        ForeignKey("agent_tool_definitions.id"),
        nullable=False,
        index=True,
    )
    enabled = Column(Boolean, nullable=False, default=True)
    binding_config = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class AgentWorkflowDefinition(Base):
    """数据驱动的工作流定义，不在代码中维护固定阶段顺序。"""

    __tablename__ = "agent_workflow_definitions"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "workflow_key",
            "version",
            name="uq_agent_workflow_project_key_version",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    workflow_key = Column(String(120), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=False, default="")
    definition = Column(JSON, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    builtin = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentGenerationDocument(Base):
    """保存在生成工作台的需求，原件和页图独立于知识库资产。"""

    __tablename__ = "agent_generation_documents"
    __table_args__ = (
        UniqueConstraint("project_id", "user_id", "current_slot", name="uq_agent_generation_current_document"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    filename = Column(String(255), nullable=False)
    content_hash = Column(String(64), nullable=False)
    content = Column(LONGTEXT, nullable=False)
    # 当前需求占用 1 号位，已移除但仍被任务使用的需求保留到引用释放。
    current_slot = Column(Integer, nullable=True, default=1)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)

    doc_type = "requirement"
    parse_status = "success"


class AgentGenerationNumber(Base):
    """已完整交付的生成稿编号，按项目和冻结需求独立递增。"""

    __tablename__ = "agent_scoped_generation_numbers"
    __table_args__ = (
        UniqueConstraint("project_id", "source_key", "number", name="uq_agent_generation_source_number"),
    )

    run_id = Column(Integer, ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    source_key = Column(String(120), nullable=False)
    number = Column(Integer, nullable=False)
    evaluation_count = Column(Integer, nullable=False, default=0)


class AgentEvaluationRound(Base):
    """每份生成稿的评测轮次。"""

    __tablename__ = "agent_evaluation_rounds"
    __table_args__ = (
        UniqueConstraint("source_run_id", "round", name="uq_agent_evaluation_source_round"),
    )

    run_id = Column(Integer, ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    source_run_id = Column(Integer, nullable=False)
    round = Column(Integer, nullable=False)


class AgentRun(Base):
    """工作流一次持久运行，是平台调度与恢复的事实来源。"""

    __tablename__ = "agent_runs"

    id = Column(Integer, primary_key=True, index=True)
    generation_number = column_property(select(AgentGenerationNumber.number)
        .where(AgentGenerationNumber.run_id == id).correlate_except(AgentGenerationNumber).scalar_subquery(),
        deferred=True, group="run_numbers")
    evaluation_round = column_property(select(AgentEvaluationRound.round)
        .where(AgentEvaluationRound.run_id == id).correlate_except(AgentEvaluationRound).scalar_subquery(),
        deferred=True, group="run_numbers")
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    workflow_definition_id = Column(
        Integer,
        ForeignKey("agent_workflow_definitions.id"),
        nullable=False,
        index=True,
    )
    status = Column(String(30), nullable=False, default="pending", index=True)
    current_node_key = Column(String(160), nullable=True, index=True)
    input_payload = Column(JSON, nullable=False, default=dict)
    run_context = Column(JSON, nullable=False, default=dict)
    output_payload = Column(JSON, nullable=False, default=dict)
    error_message = Column(Text, nullable=False, default="")
    task_id = Column(String(120), nullable=True, index=True)
    claim_token = Column(String(120), nullable=True, index=True)
    heartbeat_at = Column(DateTime, nullable=True, index=True)
    lease_expires_at = Column(DateTime, nullable=True, index=True)
    parent_run_id = Column(Integer, ForeignKey("agent_runs.id"), nullable=True, index=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentNodeRun(Base):
    """工作流节点运行记录，支持独立重试、诊断与审批恢复。"""

    __tablename__ = "agent_node_runs"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "node_key",
            "attempt",
            name="uq_agent_node_run_attempt",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("agent_runs.id"), nullable=False, index=True)
    node_key = Column(String(160), nullable=False, index=True)
    node_type = Column(String(30), nullable=False)
    agent_definition_id = Column(
        Integer,
        ForeignKey("agent_definitions.id"),
        nullable=True,
        index=True,
    )
    tool_definition_id = Column(
        Integer,
        ForeignKey("agent_tool_definitions.id"),
        nullable=True,
        index=True,
    )
    status = Column(String(30), nullable=False, default="pending", index=True)
    attempt = Column(Integer, nullable=False, default=1)
    input_payload = Column(JSON, nullable=False, default=dict)
    output_payload = Column(JSON, nullable=False, default=dict)
    sdk_state = Column(JSON, nullable=False, default=dict)
    error_message = Column(Text, nullable=False, default="")
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class AgentRunEvent(Base):
    """追加式运行事件，供审计、监控和前端增量展示使用。"""

    __tablename__ = "agent_run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_agent_run_event_sequence"),
    )

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("agent_runs.id"), nullable=False, index=True)
    node_run_id = Column(Integer, ForeignKey("agent_node_runs.id"), nullable=True, index=True)
    sequence = Column(Integer, nullable=False)
    event_type = Column(String(80), nullable=False, index=True)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class AgentApproval(Base):
    """高风险工具或人工门禁的持久审批请求。"""

    __tablename__ = "agent_approvals"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("agent_runs.id"), nullable=False, index=True)
    node_run_id = Column(Integer, ForeignKey("agent_node_runs.id"), nullable=False, index=True)
    tool_definition_id = Column(
        Integer,
        ForeignKey("agent_tool_definitions.id"),
        nullable=True,
        index=True,
    )
    status = Column(String(30), nullable=False, default="pending", index=True)
    request_payload = Column(JSON, nullable=False, default=dict)
    decision_payload = Column(JSON, nullable=False, default=dict)
    requested_at = Column(DateTime, server_default=func.now(), index=True)
    decided_at = Column(DateTime, nullable=True)
    decided_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
