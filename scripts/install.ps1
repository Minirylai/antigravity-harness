# PowerShell 5.1 compatible. Run from a trusted Starter directory.
$ErrorActionPreference = 'Stop'
$forward = @('--install')
for ($i = 0; $i -lt $args.Count; $i++) {
    switch -Regex ($args[$i]) {
        '^--?Dry-?Run$' { $forward += '--dry-run'; break }
        '^--?Skip-?Tools$' { $forward += '--skip-tools'; break }
        '^--?Powertools$' { $forward += '--powertools'; break }
        '^--?Home$' {
            $i++
            if ($i -ge $args.Count) { throw 'Supply a directory after -Home.' }
            $forward += @('--home', $args[$i]); break
        }
        default { throw 'Use -DryRun, -SkipTools, -Home <dir>, or -Powertools.' }
    }
}
$script = Join-Path $PSScriptRoot 'render_starter_configs.py'
if ($env:STARTER_PYTHON) {
    & $env:STARTER_PYTHON -B $script @forward
} elseif (Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue) {
    & python.exe -B $script @forward
} elseif (Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue) {
    & py.exe -3 -B $script @forward
} else {
    throw 'Python 3.12 or newer is required.'
}
exit $LASTEXITCODE
