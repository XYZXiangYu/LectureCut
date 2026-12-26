# Windows x64. Keep the optional Qt and libmpv runtime inside the project.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = '.\.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) {
        python -m venv .venv
        if ($LASTEXITCODE) { throw 'Could not create the virtual environment.' }
    }
    & $python -c "import platform, struct, sys; sys.exit(platform.machine().lower() not in ('amd64','x86_64') or struct.calcsize('P') != 8)"
    if ($LASTEXITCODE) { throw 'This installer needs Windows x64 and a 64-bit Python interpreter.' }
    & $python -m pip install -r requirements-player.txt
    if ($LASTEXITCODE) { throw 'Could not install player dependencies.' }

    $archive = '.\.venv\libmpv-v0.42.0.zip'
    $url = 'https://github.com/mpv-player/mpv/releases/download/v0.42.0/libmpv-v0.42.0-x86_64-w64-mingw32-lgpl.zip'
    $expected = '8e5f77430efc53ef175804ba6618527e3af0448a0dcabf04d3cc72659d1a6fce'
    if (!(Test-Path -LiteralPath $archive) -or (Get-FileHash -LiteralPath $archive).Hash -ne $expected) {
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
        throw 'libmpv checksum mismatch. The download was not installed.'
    }
    New-Item -ItemType Directory -Force -Path .\.venv\libmpv | Out-Null
    tar.exe -xf $archive -C .\.venv\libmpv libmpv-2.dll LICENSE.LGPL
    if ($LASTEXITCODE) { throw 'Could not install libmpv. Close Lecture Cut and retry.' }
    Write-Host 'Ready. Double-click Lecture Cut.cmd to start the player.'
} finally {
    Pop-Location
}
