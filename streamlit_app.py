import os

import streamlit as st

from app.ui.client import ForgeAPIClient
from app.ui.render import render_app

st.set_page_config(
    page_title="Project Forge",
    page_icon=":hammer_and_pick:",
    layout="wide",
)

render_app(
    st,
    ForgeAPIClient(
        os.getenv("FORGE_API_URL", "http://localhost:8000"),
        api_key=os.getenv("FORGE_API_KEY", ""),
    ),
    os.getenv("FORGE_UI_PASSWORD", ""),
)
