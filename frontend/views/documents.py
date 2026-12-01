"""Knowledge base: upload, ingestion jobs, indexed collection."""
import streamlit as st
from core.api import call, upload_documents
from core.config import ALLOWED_UPLOADS
from core.state import notify
from ui.components import doc_row, html_block, page_header, section, stat_strip


def _upload_card():
    with st.container(key="upload-card"):
        html_block('<div class="panel-title">Add to your private library</div>'
                   '<div class="panel-sub">PDF, TXT, Markdown or CSV · 5 MB per file by default. '
                   'Your uploads are private to your account and become searchable when indexing finishes.</div>')
        files = st.file_uploader("Upload documents", type=ALLOWED_UPLOADS, accept_multiple_files=True,
                                 label_visibility="collapsed")
        if st.button("Upload and start indexing", type="primary", disabled=not files,
                     width="stretch", key="queue_upload"):
            with st.spinner("Submitting documents…"):
                queued = upload_documents(files)
            if queued:
                notify(f"Uploaded {queued} of {len(files)} document(s). Indexing will update automatically.")


def _jobs_table(jobs):
    section("Ingestion queue", len(jobs))
    if not jobs:
        html_block('<div class="sidebar-empty">No recent uploads.</div>')
        return
    rows = []
    for job in jobs:
        status = job.get("status", "pending")
        label = {"pending": "Queued", "processing": "Indexing", "completed": "Ready",
                 "failed": "Failed"}.get(status, status.title())
        worker = "" if status == "completed" else (
            "Worker active" if job.get("worker_online") else "Waiting for worker")
        error = job.get("error") or ("Upload again to retry." if status == "failed" else "")
        rows.append({"Document": job.get("filename", "Document"), "Status": label,
                     "Worker": worker, "Chunks": job.get("chunks_stored") or "", "Details": error})
    st.dataframe(rows, hide_index=True, width="stretch")


def _remove_document(doc_names):
    with st.expander("Remove a document"):
        st.warning("This permanently deletes the document and its indexed chunks from your library.")
        doc_id = st.selectbox("Document", list(doc_names), format_func=doc_names.get,
                              key="delete_document_id")
        sure = st.checkbox("I understand this can't be undone", key="confirm_document")
        if st.button("Remove document", type="primary", disabled=not sure,
                     key="remove_document") and call("DELETE", f"/documents/{doc_id}"):
            notify("Document removed.")


def render(docs, docs_ok, doc_names):
    jobs = call("GET", "/ingest/jobs") or []
    page_header(
        "Library", "Your documents",
        "Your private searchable library and its indexing queue.",
        status=(f"{len(docs)} indexed", "" if docs else "is-warn"),
    )
    stat_strip([
        ("Indexed", len(docs) if docs_ok else 0, "Private to your account"),
        ("In progress", sum(job.get("status") in ("pending", "processing") for job in jobs),
         "Running ingestion jobs"),
        ("Needs attention", sum(job.get("status") == "failed" for job in jobs), "Failed jobs"),
    ])
    _upload_card()
    html_block('<div style="height:14px"></div>')
    _jobs_table(jobs)

    section("Collection", len(docs) if docs_ok else None)
    if docs:
        for document in docs:
            doc_row(document.get("filename", "Document"), f"Document #{document.get('id')}", "Ready")
        _remove_document(doc_names)
    elif docs_ok:
        message = "The collection is empty."
        message += " Add the first document above."
        html_block(f'<div class="sidebar-empty">{message}</div>')
