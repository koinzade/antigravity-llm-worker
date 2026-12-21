# Safe Windows installer / updater for llm-worker (Antigravity, Claude Code, OpenAI Codex)
# Preserves existing config.json, mcp_config.json, config.toml entries, and logs/.
# Usage:
#   .\install.ps1                     # Default: Antigravity
#   .\install.ps1 -Target claude      # Claude Code plugin
#   .\install.ps1 -Target codex       # OpenAI Codex skill + config.toml
#   .\install.ps1 -Target all         # Install/update all three
param(
    [ValidateSet("antigravity", "claude", "codex", "all")]
    [string]$Target = "antigravity"
)

$ErrorActionPreference = "Stop"
$RepoUrl = "https://github.com/koinzade/antigravity-llm-worker.git"

function Sync-Repo([string]$DestDir) {
    if (Test-Path (Join-Path $DestDir ".git")) {
        Write-Host "Updating existing LLM Worker in $DestDir..." -ForegroundColor Cyan
        Push-Location $DestDir
        try { git pull --ff-only } finally { Pop-Location }
    } else {
        Write-Host "Installing LLM Worker into $DestDir..." -ForegroundColor Cyan
        New-Item -ItemType Directory -Force -Path (Split-Path $DestDir) | Out-Null
        git clone $RepoUrl $DestDir
    }
}

function Install-Antigravity {
    $PluginDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\llm-worker"
    Sync-Repo $PluginDir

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
    Write-Host "Antigravity ready! Enable 'LLM Worker' in Plugins Manager (or toggle Off -> On to reload)." -ForegroundColor Green
}

function Install-Claude {
    $PluginDir = Join-Path $env:USERPROFILE ".claude\plugins\llm-worker"
    Sync-Repo $PluginDir
    Write-Host "Claude Code plugin ready at $PluginDir" -ForegroundColor Green
    Write-Host "  Load with: claude --plugin-dir `"$PluginDir`"" -ForegroundColor Gray
    Write-Host "  Optional rules: append adapters/claude/CLAUDE.md to your CLAUDE.md." -ForegroundColor Gray
}

function Install-Codex {
    $SkillDir = Join-Path $env:USERPROFILE ".agents\skills\llm-worker"
    Sync-Repo $SkillDir

    $CodexDir = Join-Path $env:USERPROFILE ".codex"
    $CodexCfg = Join-Path $CodexDir "config.toml"
    New-Item -ItemType Directory -Force -Path $CodexDir | Out-Null

    $InstallFwd = $SkillDir -replace "\\", "/"
    $Existing = if (Test-Path $CodexCfg) { Get-Content -Raw $CodexCfg } else { "" }

    if ($Existing -match "\[mcp_servers\.llm-worker\]") {
        Write-Host "Preserved existing [mcp_servers.llm-worker] in $CodexCfg" -ForegroundColor Yellow
    } else {
        $Block = @"

[mcp_servers.llm-worker]
command = "python"
args = ["$InstallFwd/skills/llm-worker/mcp_server.py"]
startup_timeout_sec = 15
tool_timeout_sec = 180

[mcp_servers.llm-worker.env]
PYTHONUTF8 = "1"
PYTHONIOENCODING = "utf-8"
LLM_WORKER_HOST = "codex"
"@
        Add-Content -Path $CodexCfg -Value $Block -Encoding UTF8
        Write-Host "Added [mcp_servers.llm-worker] to $CodexCfg" -ForegroundColor Green
    }
    Write-Host "OpenAI Codex ready! Skill installed at $SkillDir" -ForegroundColor Green
}

switch ($Target) {
    "antigravity" { Install-Antigravity }
    "claude"      { Install-Claude }
    "codex"       { Install-Codex }
    "all"         { Install-Antigravity; Install-Claude; Install-Codex }
}
