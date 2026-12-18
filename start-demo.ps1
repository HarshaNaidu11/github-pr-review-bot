$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $pythonExecutable = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $pythonExecutable)) {
        python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
        & $pythonExecutable -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    }
    $env:DATABASE_URL = 'sqlite:///./demo.db'
    $env:GITHUB_WEBHOOK_SECRET = 'local-demo-secret'
    $env:DASHBOARD_TOKEN = 'reviewbot-demo'
    $env:PUBLISH_REVIEWS = 'false'
    $env:LLM_MODEL = ''
    $env:EMBEDDING_MODEL = ''
    & $pythonExecutable -m app.demo
    if ($LASTEXITCODE -ne 0) { throw 'Demo setup failed.' }
    Write-Host 'Dashboard: http://127.0.0.1:8000'
    Write-Host 'Demo dashboard token: reviewbot-demo'
    & $pythonExecutable -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
} finally {
    Pop-Location
}
