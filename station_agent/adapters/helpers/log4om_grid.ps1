# Precte tabulku clusteru z beziciho Log4OM2 (jen cteni) a vypise JSON na stdout.
# Vystup: {"ok":true,"rows":[{...}]} nebo {"ok":false,"error":"..."}
param([int]$MaxRows = 200)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
try {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $A = [System.Windows.Automation.AutomationElement]
    $Scope = [System.Windows.Automation.TreeScope]
    $All = [System.Windows.Automation.Condition]::TrueCondition
    $p = Get-Process L4ONG -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $p) { throw 'log4om_not_running' }
    $win = $A::RootElement.FindFirst($Scope::Children, (New-Object System.Windows.Automation.PropertyCondition($A::ProcessIdProperty, $p.Id)))
    if (-not $win) { throw 'log4om_window_not_found' }
    $isTable = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Table)
    $grid = $null
    foreach ($t in $win.FindAll($Scope::Descendants, $isTable)) {
        if ($t.FindFirst($Scope::Descendants, (New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, 'Reliability')))) { $grid = $t; break }
    }
    if (-not $grid) { throw 'cluster_grid_not_found' }
    # vsechny bunky jednim dotazem i s hodnotami (rychlejsi nez po radcich)
    $cache = New-Object System.Windows.Automation.CacheRequest
    $cache.Add($A::NameProperty)
    $cache.Add([System.Windows.Automation.ValuePattern]::Pattern)
    $cache.Add([System.Windows.Automation.ValuePattern]::ValueProperty)
    $isEdit = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
    $scopeObj = $cache.Activate()
    try { $cells = $grid.FindAll($Scope::Descendants, $isEdit) } finally { $scopeObj.Dispose() }
    $byRow = @{}
    $empty = '(Pr' + [char]0xE1 + 'zdn' + [char]0xE9 + ')'
    foreach ($cell in $cells) {
        if ($cell.Cached.Name -notmatch '^(?<col>.+?) (?:řádek|[Rr]ow) (?<n>\d+)') { continue }
        $col = $Matches['col']; $n = [int]$Matches['n']
        if ($n -ge $MaxRows) { continue }
        $o = $null
        if (-not $cell.TryGetCachedPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$o)) { continue }
        $v = [string]$o.Cached.Value
        if ($v -eq $empty -or $v -eq '(null)') { $v = '' }
        if (-not $byRow.ContainsKey($n)) { $byRow[$n] = [ordered]@{} }
        $byRow[$n][$col] = $v
    }
    $rows = @($byRow.Keys | Sort-Object | ForEach-Object { if ($byRow[$_]['Callsign']) { [pscustomobject]$byRow[$_] } })
    ConvertTo-Json -InputObject @{ ok = $true; rows = $rows } -Depth 4 -Compress
} catch {
    ConvertTo-Json -InputObject @{ ok = $false; error = $_.Exception.Message } -Compress
}
