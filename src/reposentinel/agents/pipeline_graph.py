"""LangGraph DAG: node wiring and routing."""

from __future__ import annotations

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph

from reposentinel.agents.analysis_nodes import AnalysisNodes
from reposentinel.agents.closing_nodes import ClosingNodes
from reposentinel.agents.pipeline_log import log
from reposentinel.schemas.pipeline_state import PipelineState

PipelineApp = CompiledStateGraph[PipelineState, None, PipelineState, PipelineState]


class PipelineGraph(AnalysisNodes, ClosingNodes):
    """Connect the nodes into the pipeline."""

    def _build_graph(self) -> PipelineApp:
        workflow = StateGraph(PipelineState)

        workflow.add_node("load_memory", self._node_load_memory)
        workflow.add_node("plan", self._node_plan)
        workflow.add_node("analyze_repo", self._node_analyze_repo)
        workflow.add_node("scout_content", self._node_scout_content)
        workflow.add_node("synthesize", self._node_synthesize)
        workflow.add_node("validate", self._node_validate)
        workflow.add_node("await_approval", self._node_await_approval)
        workflow.add_node("post_run_analyst", self._node_post_run_analyst)
        workflow.add_node("handle_failure", self._node_handle_failure)

        workflow.set_entry_point("load_memory")
        workflow.add_edge("load_memory", "plan")
        workflow.add_edge("plan", "analyze_repo")
        # Stop at the node that failed. Carrying on with empty data is what
        # turned a dead API key into "QA validation failed, score 0.0".
        for node, next_node in (
            ("analyze_repo", "scout_content"),
            ("scout_content", "synthesize"),
            ("synthesize", "validate"),
        ):
            workflow.add_conditional_edges(
                node, self._route_on_error, {"continue": next_node, "fail": "handle_failure"}
            )

        workflow.add_conditional_edges(
            "validate",
            self._route_after_validation,
            {
                "approve": "await_approval",
                "retry": "synthesize",
                "fail": "handle_failure",
            },
        )

        # Publishing resumes in the API process: see publish_approved_run.
        workflow.add_edge("await_approval", END)

        workflow.add_edge("post_run_analyst", END)
        workflow.add_edge("handle_failure", "post_run_analyst")

        return workflow.compile()

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    @staticmethod
    def _route_on_error(state: PipelineState) -> str:
        return "fail" if state.get("error") else "continue"

    def _route_after_validation(self, state: PipelineState) -> str:
        if state.get("error"):
            return "fail"
        vdata = state.get("validation_data") or {}
        decision = vdata.get("decision", "FAIL")
        retry_count = state.get("retry_count", 0)
        if decision == "PASS":
            return "approve"
        if retry_count < self._s.max_retries:
            log.info("pipeline.retrying_synthesis", run_id=state["run_id"], retry=retry_count + 1)
            return "retry"
        return "fail"
