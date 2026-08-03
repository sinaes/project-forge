import hmac
import json
from typing import Any

from app.ui.client import BackendUnavailable, ForgeAPIClient, ForgeAPIError
from app.ui.view_models import (
    agent_rows,
    artifact_rows,
    current_task,
    progress_fraction,
    run_rows,
    status_label,
    timeline_rows,
)

PAGES = ("Start Run", "Runs", "Run Detail", "Artifacts")
WORKFLOW_TYPES = {
    "Opportunity discovery": "opportunity_discovery",
    "Runtime test": "runtime_test",
}


def render_app(st: Any, client: ForgeAPIClient, access_password: str = "") -> None:
    if not _authenticate(st, access_password):
        return
    st.title("Project Forge")
    st.caption("Start and monitor autonomous digital-product workflows.")
    try:
        client.health()
    except BackendUnavailable as exc:
        st.error(str(exc))
        st.info("Start the FastAPI backend, then refresh this page.")
        return
    except ForgeAPIError as exc:
        st.error(str(exc))
        return

    page = st.sidebar.radio("Navigation", PAGES, key="page")
    st.sidebar.caption(f"Backend: {client.base_url}")
    try:
        if page == "Start Run":
            _render_start(st, client)
        elif page == "Runs":
            _render_runs(st, client)
        elif page == "Run Detail":
            _render_detail(st, client)
        else:
            _render_artifacts(st, client)
    except BackendUnavailable as exc:
        st.error(str(exc))
        st.info("The backend became unavailable. Refresh after it restarts.")
    except ForgeAPIError as exc:
        st.error(str(exc))


def _authenticate(st: Any, access_password: str) -> bool:
    if not access_password:
        return True
    if st.session_state.get("authenticated") is True:
        return True
    st.title("Project Forge")
    entered = st.text_input("Access password", type="password")
    if st.button("Unlock", type="primary"):
        if hmac.compare_digest(entered, access_password):
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("Incorrect password")
    return False


def _render_start(st: Any, client: ForgeAPIClient) -> None:
    st.header("Start Run")
    st.write("Define a focused goal. Project Forge handles execution and review.")
    with st.form("start_workflow"):
        workflow_label = st.selectbox("Workflow", tuple(WORKFLOW_TYPES))
        goal = st.text_area(
            "Goal",
            placeholder="Find a useful digital product for independent contractors",
        )
        niche = st.text_input("Niche or market (optional)")
        direction = st.text_input("Product direction (optional)")
        maximum_cost = st.number_input(
            "Maximum workflow cost (USD)",
            min_value=0.0,
            max_value=1000.0,
            value=5.0,
            step=0.5,
        )
        submitted = st.form_submit_button("Start workflow", type="primary")
    if not submitted:
        return
    if not goal.strip():
        st.error("Enter a workflow goal.")
        return
    workflow = client.create_workflow(
        goal=goal.strip(),
        workflow_type=WORKFLOW_TYPES[workflow_label],
        niche=niche.strip() or None,
        product_direction=direction.strip() or None,
        max_workflow_cost=float(maximum_cost),
    )
    workflow_id = str(workflow["id"])
    st.session_state["selected_workflow_id"] = workflow_id
    st.success(f"Workflow started: {workflow_id}")
    st.caption("Open Run Detail to follow agent activity.")


def _render_runs(st: Any, client: ForgeAPIClient) -> None:
    st.header("Runs")
    workflows = client.list_workflows()
    if not workflows:
        st.info("No workflows have been started yet.")
        return
    st.dataframe(run_rows(workflows), hide_index=True, use_container_width=True)
    identifiers = [str(workflow["id"]) for workflow in workflows]
    selected = st.selectbox(
        "Select workflow",
        identifiers,
        index=_selected_index(st, identifiers),
    )
    columns = st.columns(2)
    if columns[0].button("View details", type="primary"):
        st.session_state["selected_workflow_id"] = selected
        st.session_state["page"] = "Run Detail"
        st.rerun()
    if columns[1].button("Refresh"):
        st.rerun()


def _render_detail(st: Any, client: ForgeAPIClient) -> None:
    st.header("Run Detail")
    workflow_id = _workflow_selector(st, client)
    if workflow_id is None:
        return
    detail = client.get_workflow(workflow_id)
    task = current_task(detail)
    current_agent = task.get("assigned_agent", "-") if task else "-"
    current_task_name = task.get("task_type", "-") if task else "-"
    metrics = st.columns(4)
    metrics[0].metric("Status", status_label(str(detail.get("status", "unknown"))))
    metrics[1].metric("Current agent", current_agent)
    metrics[2].metric("Current task", current_task_name)
    metrics[3].metric(
        "Estimated cost", f"${float(detail.get('estimated_cost', 0)):.4f}"
    )
    st.progress(
        progress_fraction(detail),
        text=f"{len(detail.get('tasks', []))} persisted task(s)",
    )

    status = detail.get("status")
    controls = st.columns(3)
    if status in {"pending", "running"} and controls[0].button(
        "Cancel workflow",
        type="secondary",
    ):
        client.cancel_workflow(workflow_id)
        st.success("Cancellation recorded.")
        st.rerun()
    if status == "failed" and controls[0].button("Retry failed task", type="primary"):
        client.retry_workflow(workflow_id)
        st.success("Workflow retry started.")
        st.rerun()
    if controls[1].button("Refresh detail"):
        st.rerun()
    if controls[2].button("View artifacts"):
        st.session_state["page"] = "Artifacts"
        st.rerun()

    if detail.get("error_message"):
        st.error(str(detail["error_message"]))
    st.subheader("Workflow timeline")
    st.dataframe(timeline_rows(detail), hide_index=True, use_container_width=True)
    st.subheader("Agent activity")
    rows = agent_rows(detail)
    if not rows:
        st.info("No agent executions recorded yet.")
    for index, row in enumerate(rows):
        label = f"{index + 1}. {row['Agent']} - {row['Status']}"
        with st.expander(label):
            st.write(row["Summary"] or "No summary recorded.")
            st.json(row)
    with st.expander("Final workflow metadata"):
        st.json(detail.get("metadata_json", {}))


def _render_artifacts(st: Any, client: ForgeAPIClient) -> None:
    st.header("Artifacts")
    workflow_id = _workflow_selector(st, client)
    if workflow_id is None:
        return
    artifacts = client.list_artifacts(workflow_id)
    if not artifacts:
        st.info("This workflow has no generated files yet.")
        return
    st.dataframe(artifact_rows(artifacts), hide_index=True, use_container_width=True)
    choices = {
        f"v{artifact.get('version')} | {artifact.get('artifact_type')} | "
        f"{artifact.get('filename')}": artifact
        for artifact in artifacts
    }
    selected_label = st.selectbox("Select artifact", tuple(choices))
    selected = choices[selected_label]
    download = client.download_artifact(str(selected["id"]))
    st.download_button(
        "Download selected file",
        data=download.data,
        file_name=download.filename,
        mime=download.content_type,
        type="primary",
    )
    if selected.get("mime_type") == "application/json":
        try:
            st.json(json.loads(download.data.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError):
            st.warning("The selected JSON artifact cannot be previewed.")
    elif selected.get("mime_type") in {"text/markdown", "text/plain", "text/csv"}:
        st.code(download.data.decode("utf-8", errors="replace"))


def _workflow_selector(st: Any, client: ForgeAPIClient) -> str | None:
    workflows = client.list_workflows()
    if not workflows:
        st.info("No workflows have been started yet.")
        return None
    identifiers = [str(workflow["id"]) for workflow in workflows]
    selected = st.selectbox(
        "Workflow ID",
        identifiers,
        index=_selected_index(st, identifiers),
    )
    st.session_state["selected_workflow_id"] = selected
    return str(selected)


def _selected_index(st: Any, identifiers: list[str]) -> int:
    selected = st.session_state.get("selected_workflow_id")
    return identifiers.index(selected) if selected in identifiers else 0
