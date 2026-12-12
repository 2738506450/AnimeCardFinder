[CmdletBinding()]
param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$release = Join-Path $repo 'dist\AnimeCardFinder-12.1'
$source = Join-Path $repo 'src'
$build = Join-Path $repo 'build'
New-Item -ItemType Directory -Force -Path $release, $build | Out-Null

& $Python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name 'AnimeCardFinder-12.1' --icon (Join-Path $source 'anime_card_finder\desk.ico') --add-data "$source\anime_card_finder\desk.ico;anime_card_finder"  --version-file (Join-Path $PSScriptRoot 'version.txt') --paths $source --exclude-module imageio_ffmpeg `
    --distpath $release --workpath $build --specpath $build `
    (Join-Path $source 'anime_card_finder\__main__.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed. Install the project with the build extra first.' }

$notices = Join-Path $release 'licenses'
New-Item -ItemType Directory -Force -Path $notices | Out-Null
Copy-Item -LiteralPath (Join-Path $repo 'README.md'), (Join-Path $repo 'LICENSE'), (Join-Path $repo 'THIRD_PARTY_NOTICES.md') -Destination $release
Copy-Item -LiteralPath (Join-Path $repo 'docs') -Destination $release -Recurse -Force
Get-ChildItem -LiteralPath (Join-Path $repo 'licenses') -File | Copy-Item -Destination $notices
Write-Output (Join-Path $release 'AnimeCardFinder-12.1.exe')
