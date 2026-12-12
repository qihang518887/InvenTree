# Local acceptance server. Run from PowerShell; no Docker or dependency installation.
[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8000,
    [string]$NodePath,
    [switch]$CreateAdmin,
    [ipaddress]$LanAddress
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root '.venv/Scripts/python.exe'
$sample = Join-Path $root '.venv/inventree-test'
$instance = Join-Path $root '.venv/stockroom-acceptance'
$frontend = Join-Path $root 'src/frontend'
$manage = Join-Path $root 'src/backend/InvenTree/manage.py'
$lingui = Join-Path $frontend 'node_modules/@lingui/cli/dist/lingui.js'
$vite = Join-Path $frontend 'node_modules/vite/bin/vite.js'
$database = Join-Path $instance 'db.sqlite3'
$bindAddress = if ($LanAddress) { '0.0.0.0' } else { '127.0.0.1' }
$siteAddress = if ($LanAddress) { $LanAddress.IPAddressToString } else { '127.0.0.1' }
$url = "http://${siteAddress}:$Port"

if (!$NodePath) {
    $node = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($node) {
        $NodePath = $node.Source
    } else {
        $NodePath = Join-Path $env:USERPROFILE '.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe'
    }
}

foreach ($file in @($python, $NodePath, $lingui, $vite)) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "Missing required local file: $file. No dependencies were installed. Use -NodePath if needed."
    }
}
$NodePath = (Resolve-Path -LiteralPath $NodePath).Path

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Exit ${LASTEXITCODE}: $Program $($Arguments -join ' ')"
    }
}

$settings = @{
    DJANGO_SETTINGS_MODULE = 'InvenTree.settings'
    INVENTREE_CONFIG_FILE = (Join-Path $instance 'config.yaml')
    INVENTREE_SITE_URL = $url
    INVENTREE_DEBUG = 'True'
    INVENTREE_DB_ENGINE = 'sqlite3'
    INVENTREE_DB_NAME = $database
    INVENTREE_MEDIA_ROOT = (Join-Path $instance 'media')
    INVENTREE_STATIC_ROOT = (Join-Path $instance 'static')
    INVENTREE_BACKUP_DIR = (Join-Path $instance 'backup')
    INVENTREE_SECRET_KEY_FILE = (Join-Path $instance 'secret_key.txt')
    INVENTREE_PLUGIN_FILE = (Join-Path $instance 'plugins.txt')
    INVENTREE_STOCKROOM = 'True'
    INVENTREE_LANGUAGE = 'zh-hans'
    INVENTREE_STOCKROOM_INITIAL_PASSWORD = $null
    TEMP = (Join-Path $instance 'tmp')
    TMP = (Join-Path $instance 'tmp')
    SQLITE_TMPDIR = (Join-Path $instance 'tmp')
    WEASYPRINT_DLL_DIRECTORIES = (Join-Path $sample 'native/ucrt64/bin')
    CODECOV_TOKEN = $null
}

# Do not inherit another instance's INVENTREE_* settings.
$saved = @{}
foreach ($name in (@($settings.Keys) + @(Get-ChildItem Env:INVENTREE_* | ForEach-Object Name))) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

try {
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
    }
    $null = New-Item -ItemType Directory -Force -Path $instance, $env:TEMP, $env:INVENTREE_MEDIA_ROOT, $env:INVENTREE_STATIC_ROOT, $env:INVENTREE_BACKUP_DIR
    if (!(Test-Path -LiteralPath $env:INVENTREE_CONFIG_FILE)) {
        Set-Content -LiteralPath $env:INVENTREE_CONFIG_FILE -Value '{}' -Encoding ASCII
    }

    $pending = Join-Path $instance 'stockroom-init.pending'
    if (!(Test-Path -LiteralPath $database)) {
        New-Item -Path $pending -ItemType File -Force | Out-Null
        $source = Join-Path $sample 'db.sqlite3'
        $sampleMedia = Join-Path $sample 'media'
        if (!(Test-Path -LiteralPath $source -PathType Leaf) -or !(Test-Path -LiteralPath $sampleMedia -PathType Container)) {
            throw "Sample database or media missing under $sample"
        }
        Get-ChildItem -LiteralPath $sampleMedia -Force | Copy-Item -Destination $env:INVENTREE_MEDIA_ROOT -Recurse
        Invoke-Checked $python @('-c', 'import sqlite3, sys; from pathlib import Path; source = sqlite3.connect(Path(sys.argv[1]).as_uri() + ''?mode=ro'', uri=True); target = sqlite3.connect(sys.argv[2]); source.backup(target); target.close(); source.close()', $source, $database)
    }

    Invoke-Checked $python @('-m', 'babel.messages.frontend', 'compile', '-D', 'django', '-d', (Join-Path $root 'src/backend/InvenTree/locale'), '-l', 'zh_Hans')
    Write-Host 'Building the frontend from this working tree...'
    Push-Location -LiteralPath $frontend
    try {
        Invoke-Checked $NodePath @($lingui, 'compile', '--typescript')
        Invoke-Checked $NodePath @($vite, 'build')
    } finally {
        Pop-Location
    }

    Write-Host "Preparing isolated test database: $database"
    Invoke-Checked $python @($manage, 'migrate', '--noinput')
    # -CreateAdmin remains accepted for older launch instructions. Initialization is idempotent.
    if ($CreateAdmin -or (Test-Path -LiteralPath $pending)) {
        [Environment]::SetEnvironmentVariable('INVENTREE_STOCKROOM_INITIAL_PASSWORD', $saved['INVENTREE_STOCKROOM_INITIAL_PASSWORD'], 'Process')
        Invoke-Checked $python @($manage, 'initstockroom')
        if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending }
    }
    Remove-Item Env:INVENTREE_STOCKROOM_INITIAL_PASSWORD -ErrorAction SilentlyContinue

    Write-Host "Open $url/web/ after Django starts. Press Ctrl+C to stop."
    Invoke-Checked $python @('-u', $manage, 'runserver', "${bindAddress}:$Port", '--noreload')
} finally {
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process')
    }
}
