# Safe Windows installer / updater for antigravity-llm-worker
# Preserves existing config.json, mcp_config.json, and logs/.
$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/koinzade/antigravity-llm-worker.git"
$PluginDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\llm-worker"

if (Test-Path (Join-Path $PluginDir ".git")) {
    Write-Host "Updating existing LLM Worker plugin in $PluginDir..." -ForegroundColor Cyan
    Push-Location $PluginDir
    try { git pull --ff-only } finally { Pop-Location }
} else {
    Write-Host "Installing LLM Worker plugin into $PluginDir..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path (Split-Path $PluginDir) | Out-Null
    git clone $RepoUrl $PluginDir
}

$McpPath = Join-Path $PluginDir "mcp_config.json"
if (-not (Test-Path $McpPath)) {
    $Example = Get-Content -Raw (Join-Path $PluginDir "mcp_config.example.json")
    $HomeFwd = $env:USERPROFILE -replace "\\", "/"
    $Configured = $Example -replace "<USER_HOME>", $HomeFwd
    Set-Content -Path $McpPath -Value $Configured -Encoding UTF8
    Write-Host "Created $McpPath" -ForegroundColor Green
} else {
    Write-Host "Preserved existing $McpPath" -ForegroundColor Yellow
}

Write-Host "`nDone! Enable 'LLM Worker' in Antigravity Plugins Manager (or toggle Off -> On to reload)." -ForegroundColor Green
