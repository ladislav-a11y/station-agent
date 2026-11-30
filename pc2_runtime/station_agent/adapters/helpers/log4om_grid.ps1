# Precte tabulku clusteru z beziciho Log4OM2 (jen cteni) a vypise JSON na stdout.
# Vystup: {"ok":true,"rows":[{...}]} nebo {"ok":false,"error":"..."}
# -StartIfNeeded: kdyz Log4OM2 nebezi, spustit ho (Station Agent to posila jen po svem startu).
param([int]$MaxRows = 200, [switch]$StartIfNeeded)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
try {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $A = [System.Windows.Automation.AutomationElement]
    $Scope = [System.Windows.Automation.TreeScope]
    $All = [System.Windows.Automation.Condition]::TrueCondition
    Add-Type -Namespace StationAgent -Name Win -MemberDefinition '[DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr h); [DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr h, int c); [DllImport("user32.dll")] public static extern bool SetWindowPos(System.IntPtr h, System.IntPtr after, int x, int y, int cx, int cy, uint flags); [DllImport("user32.dll")] public static extern bool PostMessage(System.IntPtr h, uint m, System.IntPtr w, System.IntPtr l); [DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow(); [DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);'
    $p = Get-Process L4ONG -ErrorAction SilentlyContinue | Select-Object -First 1
    $started = $false
    if (-not $p) {
        if (-not $StartIfNeeded) { throw 'log4om_not_running' }
        $keys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
        $dir = Get-ItemProperty $keys -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like 'Log4OM*' -and $_.InstallLocation } | Select-Object -First 1 -ExpandProperty InstallLocation
        $exe = if ($dir) { Join-Path $dir 'L4ONG.exe' } else { $null }
        if (-not $exe -or -not (Test-Path $exe)) { throw 'log4om_not_installed' }
        $front = [StationAgent.Win]::GetForegroundWindow()
        Start-Process $exe -WorkingDirectory $dir
        $started = $true
        $p = $null
        foreach ($i in 1..80) {
            Start-Sleep -Milliseconds 500
            $p = Get-Process L4ONG -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($p -and $p.MainWindowTitle -like 'LOG4OM*') { break }
        }
        if (-not $p -or $p.MainWindowTitle -notlike 'LOG4OM*') { throw 'log4om_starting' }
        Start-Sleep -Seconds 5
        # Log4OM2 schovat za okno, ktere uzivatel pouzival
        [void][StationAgent.Win]::SetWindowPos($p.MainWindowHandle, [IntPtr]1, 0, 0, 0, 0, 0x13)
        if ($front -ne [IntPtr]::Zero) { [void][StationAgent.Win]::SetForegroundWindow($front) }
    }
    # Pracuje-li operator prave v Log4OM2 (okno v popredi a vstup v posledni minute), nesahat na nej vubec.
    Add-Type -Namespace StationAgent -Name Input -MemberDefinition '[StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; } [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LASTINPUTINFO p); [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr h, out uint pid); [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern System.IntPtr SendMessageTimeout(System.IntPtr h, uint m, System.IntPtr w, System.Text.StringBuilder l, uint flags, uint timeout, out System.IntPtr result);'
    if (-not $started) {
        $fgPid = [uint32]0
        [void][StationAgent.Input]::GetWindowThreadProcessId([StationAgent.Win]::GetForegroundWindow(), [ref]$fgPid)
        if ($fgPid -eq $p.Id) {
            $li = New-Object StationAgent.Input+LASTINPUTINFO
            $li.cbSize = [System.Runtime.InteropServices.Marshal]::SizeOf($li)
            [void][StationAgent.Input]::GetLastInputInfo([ref]$li)
            $idle = ([Environment]::TickCount - [int]$li.dwTime) / 1000
            if ($idle -lt 60) { throw 'log4om_in_use' }
        }
    }
    $mine = New-Object System.Windows.Automation.PropertyCondition($A::ProcessIdProperty, $p.Id)
    function Get-MainWindow { @($A::RootElement.FindAll($Scope::Children, $mine)) | Where-Object { $_.Current.Name -like 'LOG4OM*' } | Select-Object -First 1 }
    $win = Get-MainWindow
    if (-not $win) { throw 'log4om_window_not_found' }
    $h = [IntPtr]$win.Current.NativeWindowHandle
    # minimalizovane okno tabulku nezpristupni: obnovit ho dozadu, bez prevzeti fokusu
    if ([StationAgent.Win]::IsIconic($h)) {
        [void][StationAgent.Win]::ShowWindow($h, 4)
        [void][StationAgent.Win]::SetWindowPos($h, [IntPtr]1, 0, 0, 0, 0, 0x13)
        Start-Sleep -Milliseconds 800
        $win = Get-MainWindow
    }
    # cteme jen hlavni okno (oddelena okna clusteru maji vlastni filtry)
    $isTable = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Table)
    $hasRel = New-Object System.Windows.Automation.PropertyCondition($A::NameProperty, 'Reliability')
    function Find-Grid { foreach ($t in $win.FindAll($Scope::Descendants, $isTable)) { if ($t.FindFirst($Scope::Descendants, $hasRel)) { return $t } } return $null }
    $grid = Find-Grid
    if (-not $grid) {
        # prepnout na zalozku Cluster klavesou F8 poslanou primo oknu (bez mysi a bez fokusu)
        [void][StationAgent.Win]::PostMessage($h, 0x100, [IntPtr]0x77, [IntPtr]0x00420001)
        [void][StationAgent.Win]::PostMessage($h, 0x101, [IntPtr]0x77, [IntPtr]([int64]0xC0420001))
        foreach ($i in 1..8) { Start-Sleep -Milliseconds 500; $grid = Find-Grid; if ($grid) { break } }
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
    # rozepsana volaci znacka v zadavacim okne (prazdne pole ukazuje napis CALLSIGN)
    $entry = ''
    try {
        $isPane = New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Pane)
        $wr = $win.Current.BoundingRectangle
        $box = $null
        foreach ($e in $win.FindAll($Scope::Descendants, $isPane)) {
            $c = $e.Current
            if ($c.ClassName -notlike '*.EDIT.*') { continue }
            $r = $c.BoundingRectangle
            if ([double]::IsInfinity($r.Y)) { continue }
            if (($r.X - $wr.X) -lt 80 -and ($r.Y - $wr.Y) -lt 180 -and $r.Width -ge 120 -and $r.Height -ge 24) { $box = $c; break }
        }
        if ($box) {
            $sb = New-Object System.Text.StringBuilder 64
            $res = [IntPtr]::Zero
            [void][StationAgent.Input]::SendMessageTimeout([IntPtr]$box.NativeWindowHandle, 0x000D, [IntPtr]64, $sb, 2, 1000, [ref]$res)
            $t = $sb.ToString().Trim().ToUpperInvariant()
            if ($t -and $t -ne 'CALLSIGN' -and $t -match '^[A-Z0-9/]{3,16}$') { $entry = $t }
        }
    } catch {}
    ConvertTo-Json -InputObject @{ ok = $true; rows = $rows; entry = $entry } -Depth 4 -Compress
} catch {
    ConvertTo-Json -InputObject @{ ok = $false; error = $_.Exception.Message } -Compress
}
