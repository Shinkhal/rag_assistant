"""Entry point: streamlit run frontend/app.py"""
import sys
from pathlib import Path

import streamlit as st

# Make the local packages importable regardless of how the script is launched.
FRONTEND_DIR = str(Path(__file__).resolve().parent)
if FRONTEND_DIR not in sys.path:
    sys.path.insert(0, FRONTEND_DIR)

st.set_page_config(page_title="Document Intelligence", page_icon="📄",
                   layout="wide", initial_sidebar_state="expanded")

from core import session, state
from core.api import call
from ui import layout, styles
from views import auth, chat, documents, sidebar, system


@st.fragment(run_every="3s")
def watch_ingestion():
    """Poll active jobs without requiring the user to refresh the whole page."""
    jobs = call("GET", "/ingest/jobs") or []
    current = {job["job_id"]: job.get("status") for job in jobs}
    previous = st.session_state.ingestion_statuses
    terminal_transition = any(
        previous.get(job_id) != status and
        status in {"completed", "failed"}
        for job_id, status in current.items()
    )
    st.session_state.ingestion_statuses = current
    if terminal_transition:
        st.rerun()

state.init()
styles.inject()

if not session.restore():
    auth.render()
    st.stop()

pages = ["Chat", "Documents"] + (["System"] if state.is_admin() else [])
if st.session_state.page not in pages:
    st.session_state.page = "Chat"
layout.inject(st.session_state.page == "Chat")

chats_result = call("GET", "/conversations/list")
chats = chats_result or []
if chats_result is not None:
    known = {c["id"] for c in chats}
    if st.session_state.chat_id is None:
        # A refresh (or a shared link) can point back at a conversation.
        try:
            requested = int(st.query_params.get("chat", ""))
        except (TypeError, ValueError):
            requested = None
        if requested in known:
            st.session_state.chat_id = requested
    elif st.session_state.chat_id not in known:
        st.session_state.chat_id = None
    if st.session_state.chat_id is not None:
        st.query_params["chat"] = str(st.session_state.chat_id)
    elif "chat" in st.query_params:
        del st.query_params["chat"]

docs_result = call("GET", "/documents")
docs = docs_result or []
doc_names = {d["id"]: d["filename"] for d in docs}
watch_ingestion()

sidebar.render(chats, chats_result is not None)
state.show_notice()

page = st.session_state.page
if page == "Chat":
    chat.render(chats, docs, docs_result is not None, doc_names)
elif page == "Documents":
    documents.render(docs, docs_result is not None, doc_names)
else:
    system.render()
