"""Server-side Streamlit session helpers.

Streamlit session state is held by the Streamlit process and is not exposed to
browser JavaScript. Keep the bearer token there for the lifetime of the
session; never copy it into a readable cookie or URL.
"""
import streamlit as st


def remember(token: str) -> None:
    """Keep a freshly issued token in server-side Streamlit state."""
    st.session_state.token = token


def forget() -> None:
    """Remove the token from the current Streamlit session."""
    st.session_state.token = None


def restore() -> bool:
    """Validate the token already held by this Streamlit session.

    A browser refresh starts a new Streamlit session and requires a new
    sign-in. This is intentional: a bearer token is never persisted in a
    JavaScript-readable browser cookie.
    """
    # The token is already held in server-side state. API calls validate it;
    # a 401 response clears the state in ``core.api.call``. Avoid probing on
    # every Streamlit rerun, which would add latency and duplicate requests.
    return bool(st.session_state.get("token"))
