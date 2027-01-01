# Build the Rust MK9 HID helper from source.
#
# Requirements: rustc 1.101.0 with the x86_64-pc-windows-gnu host toolchain.
# Install (rustup): rustup toolchain install 1.101.0-x86_64-pc-windows-gnu
#
# Usage (from the repository root):
#   powershell -NoProfile -ExecutionPolicy Bypass -File dsh-plugin\build-helper-rust.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File dsh-plugin\build-helper-rust.ps1 -Rustc C:\path\to\rustc.exe
#   # Replace the bundled helper (stop the plugin first; explicit -Force required):
#   powershell -NoProfile -ExecutionPolicy Bypass -File dsh-plugin\build-helper-rust.ps1 -Output dsh-plugin\mk9_hid.exe -Force
#
# The default output is .tmp/mk9_hid_build/mk9_hid.exe so a routine build never
# overwrites the bundled helper. Source paths are remapped out of the binary.
param(
    [string]$Source,
    [string]$Output,
    [string]$OptLevel = 's',
    [string]$Rustc = 'rustc',
    [switch]$Force,
    [switch]$AllowAnyRustc
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $Source) { $Source = Join-Path $projectRoot 'dsh-plugin\mk9_hid.rs' }
if (-not $Output) { $Output = Join-Path $projectRoot '.tmp\mk9_hid_build\mk9_hid.exe' }
$Source = (Resolve-Path -LiteralPath $Source).Path
$Output = [System.IO.Path]::GetFullPath($Output)
$bundled = [System.IO.Path]::GetFullPath((Join-Path $projectRoot 'dsh-plugin\mk9_hid.exe'))
if ($Output -ieq $bundled -and -not $Force) {
    throw "Refusing to overwrite the bundled helper ($bundled). Stop the plugin and rerun with -Force if this is intentional, or omit -Output to build under .tmp."
}

$rustcCmd = Get-Command $Rustc -ErrorAction Stop
$rustcExe = $rustcCmd.Source
$version = (& $rustcExe --version 2>&1 | Out-String).Trim()
$verbose = (& $rustcExe -vV 2>&1 | Out-String)
Write-Host "rustc: $version"
if (-not $AllowAnyRustc) {
    if ($version -notmatch '^rustc 1\.101\.0 ') {
        throw "This release is built with rustc 1.101.0 ($version found). Install it with: rustup toolchain install 1.101.0-x86_64-pc-windows-gnu; or pass -AllowAnyRustc (binary hash will differ)."
    }
    if ($verbose -notmatch '(?m)^host: x86_64-pc-windows-gnu\s*$') {
        throw "This release targets the x86_64-pc-windows-gnu host toolchain. Pass -AllowAnyRustc to override."
    }
}

$outDir = Split-Path -Parent $Output
if ($outDir -and -not (Test-Path -LiteralPath $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

# Keep absolute build-machine paths out of panic messages and debug strings.
$sourceDir = Split-Path -Parent $Source
$remap = @(
    "--remap-path-prefix=$projectRoot=.",
    "--remap-path-prefix=$($projectRoot.Replace('\', '/'))=.",
    "--remap-path-prefix=$sourceDir=.",
    "--remap-path-prefix=$($sourceDir.Replace('\', '/'))=."
)
Write-Host "rustc: $rustcExe"
Write-Host "src: $Source"
Write-Host "out: $Output"

$flags = @('--edition=2021', '-C', ("opt-level=" + $OptLevel), '-C', 'lto=fat', '-C', 'codegen-units=1', '-C', 'panic=abort', '-C', 'strip=symbols', '-C', 'target-feature=+crt-static') + $remap
& $rustcExe @flags -o $Output $Source
if ($LASTEXITCODE -ne 0) {
    Write-Host 'full optimization flags failed; retrying with -C opt-level=s -C panic=abort -C strip=symbols (no lto/crt-static)'
    $fallback = @('--edition=2021', '-C', ("opt-level=" + $OptLevel), '-C', 'panic=abort', '-C', 'strip=symbols') + $remap
    & $rustcExe @fallback -o $Output $Source
    if ($LASTEXITCODE -ne 0) { throw "rustc failed with exit code $LASTEXITCODE" }
}
$file = Get-Item -LiteralPath $Output
$hash = Get-FileHash -LiteralPath $Output -Algorithm SHA256
Write-Host ("built: {0} bytes, sha256 {1}" -f $file.Length, $hash.Hash.ToLower())
