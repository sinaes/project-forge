$ErrorActionPreference = "Stop"

if (-not $env:FORGE_API_URL) {
    $env:FORGE_API_URL = "http://localhost:8000"
}

& .\.venv\Scripts\python.exe -m streamlit run streamlit_app.py `
    --server.address=localhost `
    --server.port=8501
