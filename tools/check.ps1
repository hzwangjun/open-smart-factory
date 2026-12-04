# tools/check.ps1  Windows native entry, strict port of tools/check.sh guard sequence, args, and exit semantics.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File tools/check.ps1
# Exit: 0 = all green; non-zero = any failure (same as check.sh).
#
# Guard list is locked by static/smoke.test.js cross-script parity assertion.

$ErrorActionPreference = 'Stop'
Set-Location (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) '..') | Out-Null

function Resolve-Bin {
    param([string]$Default, [string[]]$Candidates, [string]$Label)
    foreach ($c in $Candidates) {
        if (Test-Path $c) { return (Resolve-Path $c).Path }
    }
    $onPath = Get-Command $Default -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    Write-Host "FATAL: $Label not found. Candidates all missing, not on PATH. Cannot skip."
    exit 1
}

$PY_BIN  = Resolve-Bin -Default 'python' -Candidates @('.venv/Scripts/python.exe','.venv/bin/python') -Label 'Python(.venv)'
$NODE_BIN = Resolve-Bin -Default 'node'  -Candidates @('node') -Label 'Node.js'

$fail = $false
$guardCount = 0
$greenCount = 0
$redCount = 0

# Returns the exit code. Caller handles fail-fast / non-fail-fast logic.
function Invoke-Guard {
    param(
        [string]$Title,
        [string]$Bin,
        [string[]]$BinArgs,
        [bool]$FailFast = $true
    )
    $script:guardCount++
    Write-Host "==== $Title ===="
    Write-Host "  > $Bin $($BinArgs -join ' ')"
    "`n" | & $Bin @BinArgs | Out-Host
    $rc = $LASTEXITCODE
    if ($rc -ne 0) {
        $script:redCount++
        if ($FailFast) {
            Write-Host "FAIL exit=$rc"
            exit $rc
        } else {
            Write-Host "FAIL exit=$rc (non-fail-fast, continuing)"
            $script:fail = $true
        }
    } else {
        $script:greenCount++
        Write-Host "  pass"
    }
    return  # don't echo rc  Invoke-Guard is called as statement
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()

# Guard 1: gen_daisy_themes.py --check (check.sh L20-33, fail-fast)
Invoke-Guard -Title 'theme vars: gen_daisy_themes.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/gen_daisy_themes.py','--check')

# Guard 2: check_ui_tokens.py --check (check.sh L35-44, fail-fast)
Invoke-Guard -Title 'ui token parity: check_ui_tokens.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_ui_tokens.py','--check')

# Guard 2b: check_token_refs.py --check (inserted 2026-11-06, fail-fast)
# Kept as "2b" on purpose: the parity guard in smoke.test.js checks the real call
# order, not these labels; renumbering the 12 following guards is pointless noise.
# Must stay between check_ui_tokens and type_scale_audit (same slot as check.sh).
# ASCII-only: PS 5.1 reads a BOM-less .ps1 as ANSI (see note near Guard 13).
Invoke-Guard -Title 'dangling css vars: check_token_refs.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_token_refs.py','--check')

Invoke-Guard -Title 'css token source boundary tests' `
             -Bin $PY_BIN -BinArgs @('tools/test_check_token_refs.py')

# Guard 3: type_scale_audit.py --check (check.sh L46-55, fail-fast)
Invoke-Guard -Title 'type scale: type_scale_audit.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/type_scale_audit.py','--check')

# Guard 4: check_color_tokens.py (check.sh L57-67, fail-fast, NO --check)
Invoke-Guard -Title 'color tokens: check_color_tokens.py' `
             -Bin $PY_BIN -BinArgs @('tools/check_color_tokens.py')

# Guard 5: check_motion.py (check.sh L69-78, fail-fast)
Invoke-Guard -Title 'motion: check_motion.py' `
             -Bin $PY_BIN -BinArgs @('tools/check_motion.py')

# Guard 5b: check_anti_slop.py --check (inserted 2026-12-04, fail-fast)
# 守"设计味"：跨色相渐变 / emoji 当图标 / 后台 700+ 字重。规则见 docs/anti_slop.md。
Invoke-Guard -Title 'anti-slop: check_anti_slop.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_anti_slop.py','--check')

# Guard 6: check_class_prefix.py --check (check.sh L80-90, fail-fast)
Invoke-Guard -Title 'class prefix: check_class_prefix.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_class_prefix.py','--check')

# Guard 7: check_hotpath.py (check.sh L92-102, fail-fast)
Invoke-Guard -Title 'hot path: check_hotpath.py' `
             -Bin $PY_BIN -BinArgs @('tools/check_hotpath.py')

# Guard 8: static/js/ws_slots.test.js (check.sh , fail-fast)
# 2026-11-01  347 ****
#  1345  ws_twin3d.js ENOENT  700 
#   
Invoke-Guard -Title 'ws_slots pure functions: node static/js/ws_slots.test.js' `
             -Bin $NODE_BIN -BinArgs @('static/js/ws_slots.test.js')

# Guard 9: static/rack_color_invariants.test.js (fail-fast)
# 2026-11-01 
Invoke-Guard -Title 'rack color invariants: node static/rack_color_invariants.test.js' `
             -Bin $NODE_BIN -BinArgs @('static/rack_color_invariants.test.js')

# Guard 10: static/sched_gantt.test.js (fail-fast)
Invoke-Guard -Title 'sched gantt: node static/sched_gantt.test.js' `
             -Bin $NODE_BIN -BinArgs @('static/sched_gantt.test.js')

# Guard 11: static/twin_site.test.js (fail-fast)
Invoke-Guard -Title 'twin site tree: node static/twin_site.test.js' `
             -Bin $NODE_BIN -BinArgs @('static/twin_site.test.js')

# Guard 12: static/twin_zone.test.js (fail-fast)
Invoke-Guard -Title 'twin zone: node static/twin_zone.test.js' `
             -Bin $NODE_BIN -BinArgs @('static/twin_zone.test.js')

# Guard 13: probe skip honesty (no server needed; EXPECTED exit 3 = SKIPPED, not pass).
# Why this belongs in the static gate: check.sh does not touch the DB, so it cannot run
# twin-flow-drawer assertions. But if even "what happens without a real DB" is left
# unverified, that probe can be edited to exit 0 and silently pass -- and then
# "these guards did not run today" disappears from the output (same class as a dead test).
# NOTE: this file is ASCII-only on purpose: PS 5.1 reads a BOM-less .ps1 as ANSI,
# so non-ASCII text here gets mis-decoded and breaks the parser. Keep it English.
# Signature line (parsed by static/smoke.test.js parity guard).
# Only comment lines carrying GUARD-SIGNATURE: are counted; a plain comment
# must never be able to fake a guard (2026-11-10, F2).
# GUARD-SIGNATURE: -BinArgs @('tools/probes/twin-flow-drawer.mjs','--self-check-skip')
$script:guardCount++
Write-Host '==== probe skip honesty: twin-flow-drawer --self-check-skip (expect exit 3 = skipped) ===='
Write-Host "  > $NODE_BIN tools/probes/twin-flow-drawer.mjs --self-check-skip"
# NOTE: args go through a variable on purpose -- the parity guard in
# static/smoke.test.js also parses the ampersand-call form below and would count
# this block twice (once from the signature line above, once from here).
$probeArgs = @('tools/probes/twin-flow-drawer.mjs','--self-check-skip')
"`n" | & $NODE_BIN @probeArgs | Out-Host
$probe_rc = $LASTEXITCODE
if ($probe_rc -eq 3) {
    $greenCount++
    Write-Host '  pass (exit 3 = skipped; not a pass)'
} else {
    $redCount++
    $fail = $true
    Write-Host "FAIL exit=$probe_rc (expected 3 = skipped; turning it into 0 would mean silent pass)"
}

# Guard 14: front-end dependency boundary (ADR-0016): no build chain, no remote assets.
# Why: both failure modes are silent in development -- npm deps exist on your machine, and a
# CDN script loads fine when you have internet. They only break for someone who clones the
# repo (npm ci fails) or on a factory intranet (button does nothing, console shows one 404).
# Same slot as check.sh: after the probe, before smoke. ASCII-only (PS 5.1 reads ANSI).
Invoke-Guard -Title 'front-end dep boundary: tools/check_ui_stack.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_ui_stack.py','--check')

# Guard 15: handwritten form fields ratchet (only-down). Baseline 198 frozen 2026-11-12.
# Why: pages are migrated one per week, but "3 pages migrated" and "someone hand-wrote 5
# new fields along the way" can both be true -- the total goes back up and nobody notices.
# If the number drops, update BASELINE; if it rises, add the renderer branch first.
Invoke-Guard -Title 'handwritten field ratchet: tools/check_form_handwritten.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_form_handwritten.py','--check')

Invoke-Guard -Title 'permission audit display' `
             -Bin $NODE_BIN -BinArgs @('static/permission_audit.test.js')

Invoke-Guard -Title 'dictionary action display' `
             -Bin $NODE_BIN -BinArgs @('static/dictionary_actions.test.js')

Invoke-Guard -Title 'theme settings' `
             -Bin $NODE_BIN -BinArgs @('static/js/theme_settings.test.cjs')

Invoke-Guard -Title 'scene theme observer' `
             -Bin $NODE_BIN -BinArgs @('static/js/scene_theme.test.cjs')

Invoke-Guard -Title 'scene empty version hint' `
             -Bin $NODE_BIN -BinArgs @('static/js/scene_editor_empty_hint.test.cjs')

Invoke-Guard -Title 'machine drawer contract' `
             -Bin $NODE_BIN -BinArgs @('static/js/machine_drawer_contract.test.cjs')

# Guard: icon ligatures -- every hard-coded material-symbols name must exist in the
# vendored font. 2026-11-21: `spark` was not in the font, so the top-bar AI button
# rendered as the letters "RK" instead of an icon. No error, no test failure --
# only a screenshot caught it. ASCII-only (PS 5.1 reads ANSI).
# Same slot as check.sh: after machine drawer, before smoke.
Invoke-Guard -Title 'icon ligatures: tools/check_icon_ligatures.py --check' `
             -Bin $PY_BIN -BinArgs @('tools/check_icon_ligatures.py','--check')

# Guard 16: static/smoke.test.js (last, non-fail-fast, its rc is final exit code)
$script:guardCount++
Write-Host '==== front-end smoke: node static/smoke.test.js ===='
Write-Host "  > $NODE_BIN static/smoke.test.js"
"`n" | & $NODE_BIN 'static/smoke.test.js' | Out-Host
$smoke_rc = $LASTEXITCODE
if ($smoke_rc -eq 0) {
    $greenCount++
    Write-Host 'smoke OK'
} else {
    $redCount++
    Write-Host 'smoke FAIL (see output above)'
    $fail = $true
}

$sw.Stop()

Write-Host ''
Write-Host ("==== SUM: guards={0} green={1} red={2} elapsed={3:N1}s ====" -f $guardCount, $greenCount, $redCount, $sw.Elapsed.TotalSeconds)
if ($fail) {
    Write-Host 'check.ps1: FAILED guards'
    # FIX 2026-11-10 (F1): a failed guard must exit NON-ZERO even when smoke is green.
    # Old code was "exit $smoke_rc": probe!=3 + smoke OK => exit 0, so Windows
    # silently passed and "these guards did not run today" vanished from the log.
    # PS 5.1 has no ternary operator, hence the two-step form below.
    if ($smoke_rc -ne 0) { exit $smoke_rc }
    exit 1
}
Write-Host 'check.ps1: ALL PASSED'
exit 0
