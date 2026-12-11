<#
.SYNOPSIS
    Instala o Donnie HUD (assistente local por voz para Windows).

.DESCRIPTION
    1. Confere o Windows (10 1809+ ou 11).
    2. Confere o Python 3.10 a 3.13 (instala o 3.12 pelo winget se faltar).
    3. Confere o Ollama (instala pelo winget se faltar) e baixa o modelo.
    4. Copia o app para a pasta escolhida e cria um ambiente Python so dele.
    5. Instala as dependencias leves (requirements.txt), sem compilar nada.
    6. Cria atalhos no Menu Iniciar e, se quiser, para ligar com o Windows.

    Tudo fica dentro de -Pasta (app, ambiente, cache do pip e dados). Nada vai para a nuvem.

.EXAMPLE
    .\instalar.ps1
    .\instalar.ps1 -Pasta "E:\Donnie" -Modelo "qwen3:8b" -LigarComWindows
#>
[CmdletBinding()]
param(
    [string] $Pasta = (Join-Path $env:LOCALAPPDATA 'Donnie'),
    [string] $Modelo = 'qwen3:8b',
    [switch] $LigarComWindows,
    [switch] $SemModelo
)

$ErrorActionPreference = 'Stop'
function Info($m) { Write-Host "  $m" -ForegroundColor Cyan }
function Ok($m) { Write-Host "  + $m" -ForegroundColor Green }
function Aviso($m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Falha($m) { Write-Host "  x $m" -ForegroundColor Red; throw $m }
function Atualiza-Path {
    $env:Path = [Environment]::ExpandEnvironmentVariables(
        [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User'))
}

Write-Host ""
Write-Host "  Donnie HUD - instalador" -ForegroundColor White
Write-Host "  Pasta: $Pasta" -ForegroundColor DarkGray
Write-Host ""

# 1. Windows
$build = [Environment]::OSVersion.Version.Build
if ($build -lt 17763) { Falha "Precisa do Windows 10 1809 ou mais novo (build $build)." }
Ok "Windows build $build"

# 2. Python 3.10 a 3.13
function Acha-Python {
    foreach ($cmd in @(Get-Command python, python3, py -All -ErrorAction SilentlyContinue)) {
        try {
            $v = & $cmd.Source --version 2>$null
            if ($v -match 'Python 3\.(1[0-3])\.') { return $cmd.Source }
        } catch {}
    }
    return $null
}
$py = Acha-Python
if (-not $py) {
    Info "Python 3.10-3.13 nao encontrado. Instalando o Python 3.12 pelo winget..."
    winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements | Out-Null
    Atualiza-Path
    $py = Acha-Python
    if (-not $py) { Falha "Nao consegui instalar o Python. Instale o 3.12 em python.org e rode de novo." }
}
Ok "Python: $(& $py --version)"

# 3. Ollama + modelo
$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) {
    Info "Ollama nao encontrado. Instalando pelo winget..."
    winget install --id Ollama.Ollama -e --silent --accept-package-agreements --accept-source-agreements | Out-Null
    Atualiza-Path
    $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
    if (-not $ollama) { Falha "Nao consegui instalar o Ollama. Baixe em ollama.com e rode de novo." }
}
Ok "Ollama: $ollama"
$pronto = $false
for ($i = 0; $i -lt 30; $i++) {
    try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 2 | Out-Null; $pronto = $true; break } catch {}
    if ($i -eq 2) { Start-Process $ollama -ArgumentList 'serve' -WindowStyle Hidden }
    Start-Sleep 1
}
if (-not $pronto) { Aviso "O Ollama nao respondeu. Abra o app do Ollama e rode este instalador de novo." }
elseif (-not $SemModelo) {
    Info "Baixando o modelo $Modelo (alguns GB, so na primeira vez)..."
    & $ollama pull $Modelo
    Ok "Modelo $Modelo pronto"
}

# 4. App + ambiente proprio
$app = Join-Path $Pasta 'app'
$venv = Join-Path $Pasta 'venv'
$dados = Join-Path $Pasta 'dados'
New-Item -ItemType Directory -Force $app, $dados | Out-Null
$origem = $PSScriptRoot
$pular = @('ajustes*', 'Iniciar_Jarvis*', 'Parar_Jarvis*', 'jarvis_painel.py', '*.log')  # coisas so da maquina do autor
Get-ChildItem $origem -File | Where-Object { $n = $_.Name; $_.Extension -in '.py', '.html', '.txt', '.md', '.ps1' -and -not ($pular | Where-Object { $n -like $_ }) } |
    Copy-Item -Destination $app -Force
foreach ($pasta in 'agente', 'partes', 'ferramentas') {  # modulos do Donnie divididos em pastas (2026-12)
    $destino = Join-Path $app $pasta
    New-Item -ItemType Directory -Force $destino | Out-Null
    Get-ChildItem (Join-Path $origem $pasta) -File -Filter *.py | Copy-Item -Destination $destino -Force
}
Ok "App copiado para $app"
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
    Info "Criando o ambiente Python..."
    & $py -m venv $venv
}
$vpy = Join-Path $venv 'Scripts\python.exe'
$env:PIP_CACHE_DIR = Join-Path $Pasta 'cache\pip'
$env:HF_HOME = Join-Path $Pasta 'cache\modelos'
[Environment]::SetEnvironmentVariable('HF_HOME', $env:HF_HOME, 'User')  # modelo de voz (Whisper) fica na pasta escolhida
Info "Instalando dependencias (alguns minutos)..."
& $vpy -m pip install --upgrade pip --quiet
& $vpy -m pip install -r (Join-Path $app 'requirements.txt') --quiet
if ($LASTEXITCODE -ne 0) { Falha "pip falhou. Veja a mensagem acima." }
Ok "Dependencias instaladas"

# 5. Atalhos
$vbs = Join-Path $Pasta 'Ligar Jarvis.vbs'
@"
' Liga o Donnie HUD sem janela de console.
Set sh = CreateObject("WScript.Shell")
Set env = sh.Environment("Process")
env("JARVIS_HOME") = "$dados"
env("HF_HOME") = "$($env:HF_HOME)"
sh.CurrentDirectory = "$app"
sh.Run """$(Join-Path $venv 'Scripts\pythonw.exe')"" ""$(Join-Path $app 'jarvis_hud.py')""", 0, False
"@ | Set-Content $vbs -Encoding ASCII
$parar = Join-Path $Pasta 'Desligar Jarvis.cmd'
"@echo off`r`ntype nul > `"$app\PARAR`"`r`necho Desligando o Donnie...`r`nping -n 3 127.0.0.1 >nul" | Set-Content $parar -Encoding ASCII

$ws = New-Object -ComObject WScript.Shell
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Donnie'
New-Item -ItemType Directory -Force $menu | Out-Null
foreach ($par in @(@('Jarvis.lnk', $vbs), @('Desligar Jarvis.lnk', $parar))) {
    $l = $ws.CreateShortcut((Join-Path $menu $par[0])); $l.TargetPath = $par[1]; $l.WorkingDirectory = $Pasta; $l.Save()
}
if ($LigarComWindows) {
    $l = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk')); $l.TargetPath = $vbs; $l.WorkingDirectory = $Pasta; $l.Save()
    Ok "Liga junto com o Windows"
}
Ok "Atalhos no Menu Iniciar (pasta Donnie)"

Write-Host ""
Write-Host "  Pronto! Abra 'Donnie' no Menu Iniciar." -ForegroundColor Green
Write-Host "  Na primeira vez, um passo a passo configura nome, microfone e voz." -ForegroundColor DarkGray
Write-Host "  Voz mais natural (opcional): crie $dados\.env.local com ELEVENLABS_API_KEY=sua_chave" -ForegroundColor DarkGray
Write-Host ""
$abrir = Read-Host "  Abrir agora? (s/n)"
if ($abrir -match '^[sS]') { Start-Process wscript.exe -ArgumentList "`"$vbs`"" }
