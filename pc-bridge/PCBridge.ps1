# PCBridge.ps1 - 피클 PC 브리지 (v1.0)
# 윈도우 기본 PowerShell(5.1)만으로 도는 원격 마우스·키보드·화면 브리지입니다.
# 피클(메인)이 ntfy.sh 중계소의 비밀 방(연결 코드)으로 보낸 JSON 명령을 받아 실행하고 결과를 돌려줍니다.
# 실행: PCBridge.bat(권장) 또는  powershell -NoProfile -ExecutionPolicy Bypass -File PCBridge.ps1

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Version = '1.0'
$RelayBase = 'https://ntfy.sh'

try {
    $sp = [System.Net.ServicePointManager]::SecurityProtocol
    [System.Net.ServicePointManager]::SecurityProtocol = $sp -bor [System.Net.SecurityProtocolType]::Tls12
} catch { }

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$nativeCode = @'
using System;
using System.Runtime.InteropServices;
using System.Threading;

public static class PcBridgeNative
{
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }

    [StructLayout(LayoutKind.Sequential)]
    public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }

    [StructLayout(LayoutKind.Explicit)]
    public struct INPUTUNION
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct INPUT { public uint type; public INPUTUNION u; }

    [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();
    [DllImport("user32.dll", EntryPoint = "SetProcessDpiAwarenessContext")] private static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] private static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] private static extern void mouse_event(uint flags, uint dx, uint dy, int data, UIntPtr extra);
    [DllImport("user32.dll")] private static extern uint SendInput(uint count, INPUT[] inputs, int size);
    [DllImport("user32.dll")] private static extern bool LockWorkStation();
    [DllImport("kernel32.dll")] private static extern IntPtr GetStdHandle(int n);
    [DllImport("kernel32.dll")] private static extern bool GetConsoleMode(IntPtr h, out uint mode);
    [DllImport("kernel32.dll")] private static extern bool SetConsoleMode(IntPtr h, uint mode);

    public static void Init()
    {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); }
        catch { try { SetProcessDPIAware(); } catch { } }
    }

    public static void DisableQuickEdit()
    {
        IntPtr h = GetStdHandle(-10);
        uint mode = 0;
        if (GetConsoleMode(h, out mode))
        {
            mode = (mode & ~0x0040u) | 0x0080u;
            SetConsoleMode(h, mode);
        }
    }

    public static string CursorPos()
    {
        POINT p;
        GetCursorPos(out p);
        return p.X + "," + p.Y;
    }

    public static void MoveTo(int x, int y) { SetCursorPos(x, y); }

    public static void MouseButton(string button, bool down)
    {
        uint f;
        string b = button.ToLowerInvariant();
        if (b == "right") f = down ? 0x0008u : 0x0010u;
        else if (b == "middle") f = down ? 0x0020u : 0x0040u;
        else f = down ? 0x0002u : 0x0004u;
        mouse_event(f, 0, 0, 0, UIntPtr.Zero);
    }

    public static void Wheel(int dy, int dx)
    {
        if (dy != 0) mouse_event(0x0800u, 0, 0, dy * 120, UIntPtr.Zero);
        if (dx != 0) mouse_event(0x1000u, 0, 0, dx * 120, UIntPtr.Zero);
    }

    private static bool IsExtended(ushort vk)
    {
        switch (vk)
        {
            case 0x21: case 0x22: case 0x23: case 0x24: case 0x25: case 0x26: case 0x27: case 0x28:
            case 0x2C: case 0x2D: case 0x2E: case 0x5B: case 0x5C: case 0x5D: case 0x90:
            case 0xA3: case 0xA5: case 0x6F:
                return true;
        }
        return false;
    }

    public static void Key(ushort vk, bool up)
    {
        INPUT[] a = new INPUT[1];
        a[0].type = 1;
        a[0].u.ki.wVk = vk;
        a[0].u.ki.wScan = 0;
        uint flags = up ? 0x0002u : 0u;
        if (IsExtended(vk)) flags |= 0x0001u;
        a[0].u.ki.dwFlags = flags;
        a[0].u.ki.time = 0;
        a[0].u.ki.dwExtraInfo = IntPtr.Zero;
        SendInput(1, a, Marshal.SizeOf(typeof(INPUT)));
    }

    public static void TypeUnicode(string text, int delayMs)
    {
        foreach (char ch in text)
        {
            ushort u = (ushort)ch;
            INPUT[] a = new INPUT[2];
            a[0].type = 1;
            a[0].u.ki.wVk = 0;
            a[0].u.ki.wScan = u;
            a[0].u.ki.dwFlags = 0x0004u;
            a[0].u.ki.time = 0;
            a[0].u.ki.dwExtraInfo = IntPtr.Zero;
            a[1].type = 1;
            a[1].u.ki.wVk = 0;
            a[1].u.ki.wScan = u;
            a[1].u.ki.dwFlags = 0x0004u | 0x0002u;
            a[1].u.ki.time = 0;
            a[1].u.ki.dwExtraInfo = IntPtr.Zero;
            SendInput(2, a, Marshal.SizeOf(typeof(INPUT)));
            if (delayMs > 0) Thread.Sleep(delayMs);
        }
    }

    public static bool Lock()
    {
        return LockWorkStation();
    }
}
'@

Add-Type -TypeDefinition $nativeCode -Language CSharp
try { [PcBridgeNative]::Init() } catch { }
try { [PcBridgeNative]::DisableQuickEdit() } catch { }
try { [Console]::Title = '피클 PC 브리지' } catch { }

# ---------------------------------------------------------------------------
# 연결 코드 (한 번 만들면 이 PC에 저장되어 다음부터 그대로 씁니다)
# ---------------------------------------------------------------------------
$CodeDir = Join-Path $env:LOCALAPPDATA 'PCBridge'
$CodeFile = Join-Path $CodeDir 'code.txt'

function New-RoomCode {
    $chars = 'abcdefghjkmnpqrstuvwxyz23456789'
    $bytes = New-Object byte[] 20
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $sb = New-Object System.Text.StringBuilder
    foreach ($b in $bytes) { [void]$sb.Append($chars[$b % $chars.Length]) }
    return $sb.ToString()
}

function Format-RoomCode {
    param([string]$Flat)
    if ($Flat.Length -eq 20) {
        return ($Flat.Substring(0, 4) + '-' + $Flat.Substring(4, 4) + '-' + $Flat.Substring(8, 4) + '-' + $Flat.Substring(12, 4) + '-' + $Flat.Substring(16, 4))
    }
    return $Flat
}

function Get-RoomCode {
    try {
        if (Test-Path -LiteralPath $CodeFile) {
            $c = (Get-Content -LiteralPath $CodeFile -Raw).Trim().ToLower()
            $c = $c -replace '-', ''
            if ($c -match '^[a-z0-9]{20}$') { return $c }
        }
    } catch { }
    if (-not (Test-Path -LiteralPath $CodeDir)) {
        New-Item -ItemType Directory -Path $CodeDir -Force | Out-Null
    }
    $c = New-RoomCode
    Set-Content -LiteralPath $CodeFile -Value $c -Encoding ASCII
    return $c
}

function Write-Log {
    param([string]$Text, [string]$Color = 'Gray')
    $t = Get-Date -Format 'HH:mm:ss'
    try { Write-Host ("[{0}] {1}" -f $t, $Text) -ForegroundColor $Color } catch { }
}

# ---------------------------------------------------------------------------
# JSON (헤더에 실을 수 있게 비ASCII를 \uXXXX 로 바꾼 ASCII JSON)
# ---------------------------------------------------------------------------
function ConvertTo-AsciiJson {
    param($Object)
    $j = $Object | ConvertTo-Json -Depth 10 -Compress
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $j.ToCharArray()) {
        $n = [int]$ch
        if ($n -gt 126) { [void]$sb.AppendFormat('\u{0:x4}', $n) }
        else { [void]$sb.Append($ch) }
    }
    return $sb.ToString()
}

# ---------------------------------------------------------------------------
# 결과 보내기 (결과 방 topicRes 로)
# ---------------------------------------------------------------------------
$script:TopicRes = ''
$script:TopicCmd = ''
$script:LastId = ''
$script:Seen = @{}
$script:CurrentId = ''

function Send-Message {
    param([string]$Text, [string]$File = '')
    $url = "$RelayBase/$($script:TopicRes)"
    $tries = 0
    while ($true) {
        try {
            if ($File -ne '') {
                $headers = @{ Filename = [System.IO.Path]::GetFileName($File); Message = $Text }
                Invoke-WebRequest -UseBasicParsing -Uri $url -Method Put -InFile $File -ContentType 'application/octet-stream' -Headers $headers -TimeoutSec 90 | Out-Null
            } else {
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($Text)
                Invoke-WebRequest -UseBasicParsing -Uri $url -Method Post -Body $bytes -ContentType 'text/plain; charset=utf-8' -TimeoutSec 25 | Out-Null
            }
            return
        } catch {
            $tries++
            if ($tries -ge 5) { throw }
            $retry = $true
            $we = $_.Exception
            if ($we -is [System.Net.WebException] -and $null -ne $we.Response) {
                try {
                    $code = [int]$we.Response.StatusCode
                    if ($code -ne 429 -and $code -ne 503) { $retry = $false }
                } catch { }
            }
            if (-not $retry) { throw }
            Start-Sleep -Seconds 3
        }
    }
}

# ---------------------------------------------------------------------------
# 화면 캡처
# ---------------------------------------------------------------------------
function Get-Monitors {
    $list = @()
    $i = 0
    foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
        $i++
        $list += [ordered]@{
            index = $i
            device = $s.DeviceName
            primary = [bool]$s.Primary
            x = $s.Bounds.X
            y = $s.Bounds.Y
            w = $s.Bounds.Width
            h = $s.Bounds.Height
        }
    }
    return ,$list
}

function Get-VirtualScreenInfo {
    $v = [System.Windows.Forms.SystemInformation]::VirtualScreen
    return [ordered]@{ x = $v.X; y = $v.Y; w = $v.Width; h = $v.Height }
}

function Invoke-Screenshot {
    param($Cmd)
    $screens = [System.Windows.Forms.Screen]::AllScreens

    $mon = '1'
    if ($null -ne $Cmd.monitor -and "$($Cmd.monitor)" -ne '') { $mon = "$($Cmd.monitor)".ToLower() }

    $maxw = 1280
    if ($null -ne $Cmd.maxw -and "$($Cmd.maxw)" -ne '') { $maxw = [int]$Cmd.maxw }
    if ($maxw -lt 400) { $maxw = 400 }
    if ($maxw -gt 1920) { $maxw = 1920 }

    $quality = 75
    if ($null -ne $Cmd.quality -and "$($Cmd.quality)" -ne '') { $quality = [int]$Cmd.quality }
    if ($quality -lt 30) { $quality = 30 }
    if ($quality -gt 95) { $quality = 95 }

    if ($mon -eq 'all') {
        $r = [System.Windows.Forms.SystemInformation]::VirtualScreen
        $label = 'all'
    } elseif ($mon -eq 'primary') {
        $r = $screens[0].Bounds
        $label = 1
    } else {
        $idx = [int]$mon
        if ($idx -lt 1 -or $idx -gt $screens.Count) {
            throw "모니터 번호가 맞지 않아요. 1~$($screens.Count) 중에서 고르세요."
        }
        $r = $screens[$idx - 1].Bounds
        $label = $idx
    }

    $full = New-Object System.Drawing.Bitmap $r.Width, $r.Height
    $g = [System.Drawing.Graphics]::FromImage($full)
    try {
        $g.CopyFromScreen($r.X, $r.Y, 0, 0, $full.Size)
    } finally {
        $g.Dispose()
    }

    $srcW = $r.Width
    $srcH = $r.Height
    $nw = $srcW
    $nh = $srcH
    if ($nw -gt $maxw) {
        $nh = [int][Math]::Round($srcH * $maxw / $srcW)
        $nw = $maxw
    }

    $out = $full
    if ($nw -ne $srcW) {
        $small = New-Object System.Drawing.Bitmap $nw, $nh
        $g2 = [System.Drawing.Graphics]::FromImage($small)
        try {
            $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
            $g2.DrawImage($full, 0, 0, $nw, $nh)
        } finally {
            $g2.Dispose()
            $full.Dispose()
        }
        $out = $small
    }

    $path = Join-Path $env:TEMP ("pcbridge_" + $script:CurrentId + ".jpg")
    $codec = $null
    foreach ($enc in [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()) {
        if ($enc.MimeType -eq 'image/jpeg') { $codec = $enc }
    }
    $ep = New-Object System.Drawing.Imaging.EncoderParameters -ArgumentList @(1)
    $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter -ArgumentList @([System.Drawing.Imaging.Encoder]::Quality, [long]$quality)
    try {
        $out.Save($path, $codec, $ep)
    } finally {
        $out.Dispose()
        $ep.Dispose()
    }

    return @{
        file = $path
        data = [ordered]@{
            monitor = $label
            width = $nw
            height = $nh
            quality = $quality
            srcWidth = $srcW
            srcHeight = $srcH
        }
    }
}

# ---------------------------------------------------------------------------
# 키보드
# ---------------------------------------------------------------------------
$script:KeyNames = @{
    'enter' = 0x0D; 'return' = 0x0D; 'tab' = 0x09; 'esc' = 0x1B; 'escape' = 0x1B; 'space' = 0x20;
    'backspace' = 0x08; 'bksp' = 0x08; 'delete' = 0x2E; 'del' = 0x2E; 'insert' = 0x2D; 'ins' = 0x2D;
    'home' = 0x24; 'end' = 0x23; 'pageup' = 0x21; 'pgup' = 0x21; 'pagedown' = 0x22; 'pgdn' = 0x22;
    'up' = 0x26; 'down' = 0x28; 'left' = 0x25; 'right' = 0x27;
    'ctrl' = 0x11; 'control' = 0x11; 'shift' = 0x10; 'alt' = 0x12;
    'win' = 0x5B; 'lwin' = 0x5B; 'rwin' = 0x5C; 'apps' = 0x5D;
    'capslock' = 0x14; 'printscreen' = 0x2C; 'prtsc' = 0x2C; 'pause' = 0x13; 'numlock' = 0x90; 'scrolllock' = 0x91;
    'f1' = 0x70; 'f2' = 0x71; 'f3' = 0x72; 'f4' = 0x73; 'f5' = 0x74; 'f6' = 0x75;
    'f7' = 0x76; 'f8' = 0x77; 'f9' = 0x78; 'f10' = 0x79; 'f11' = 0x7A; 'f12' = 0x7B;
    '-' = 0xBD; '=' = 0xBB; ',' = 0xBC; '.' = 0xBE; '/' = 0xBF; '`' = 0xC0;
    '[' = 0xDB; '\' = 0xDC; ']' = 0xDD; ';' = 0xBA; "'" = 0xDE
}

function Get-VkCode {
    param([string]$Name)
    $n = $Name.ToLower()
    if ($script:KeyNames.ContainsKey($n)) { return [int]$script:KeyNames[$n] }
    if ($n.Length -eq 1) {
        $up = $n.ToUpper()
        $code = [int][char]$up[0]
        if (($code -ge 65 -and $code -le 90) -or ($code -ge 48 -and $code -le 57)) { return $code }
    }
    throw "키 이름을 모르겠어요: $Name"
}

function Send-KeyCombo {
    param([string]$Combo)
    $parts = @()
    foreach ($p in $Combo.Split('+')) {
        $t = $p.Trim()
        if ($t -ne '') { $parts += $t }
    }
    if ($parts.Count -eq 0) { throw "누를 키가 없어요." }
    $vks = @()
    foreach ($p in $parts) { $vks += (Get-VkCode $p) }
    for ($i = 0; $i -lt $vks.Count; $i++) {
        [PcBridgeNative]::Key([uint16]$vks[$i], $false)
        Start-Sleep -Milliseconds 15
    }
    Start-Sleep -Milliseconds 40
    for ($i = $vks.Count - 1; $i -ge 0; $i--) {
        [PcBridgeNative]::Key([uint16]$vks[$i], $true)
        Start-Sleep -Milliseconds 15
    }
}

function Invoke-TypeText {
    param($Cmd)
    if ($null -eq $Cmd.text) { throw "text 가 비었어요." }
    $text = [string]$Cmd.text
    $method = 'unicode'
    if ($Cmd.method) { $method = "$($Cmd.method)".ToLower() }

    if ($method -eq 'paste') {
        Set-Clipboard -Value $text
        Start-Sleep -Milliseconds 250
        Send-KeyCombo 'ctrl+v'
        return [ordered]@{ method = 'paste'; chars = $text.Length }
    }

    $delay = 12
    if ($null -ne $Cmd.delay -and "$($Cmd.delay)" -ne '') { $delay = [int]$Cmd.delay }
    if ($delay -lt 0) { $delay = 0 }
    if ($delay -gt 200) { $delay = 200 }

    $text = $text -replace "`r`n", "`n"
    $text = $text -replace "`r", "`n"

    $buf = ''
    foreach ($ch in $text.ToCharArray()) {
        $code = [int][char]$ch
        if ($code -eq 10) {
            if ($buf.Length -gt 0) { [PcBridgeNative]::TypeUnicode($buf, $delay); $buf = '' }
            Send-KeyCombo 'enter'
        } elseif ($code -eq 9) {
            if ($buf.Length -gt 0) { [PcBridgeNative]::TypeUnicode($buf, $delay); $buf = '' }
            Send-KeyCombo 'tab'
        } else {
            $buf += $ch
        }
    }
    if ($buf.Length -gt 0) { [PcBridgeNative]::TypeUnicode($buf, $delay) }
    return [ordered]@{ method = 'unicode'; chars = $text.Length }
}

# ---------------------------------------------------------------------------
# 명령 실행
# ---------------------------------------------------------------------------
function Invoke-PcCommand {
    param($Cmd)
    $name = "$($Cmd.cmd)".ToLower()

    switch ($name) {
        'ping' {
            $screens = [System.Windows.Forms.Screen]::AllScreens
            $data = [ordered]@{
                host = $env:COMPUTERNAME
                user = $env:USERNAME
                version = $Version
                screens = $screens.Count
                time = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
            }
            return @{ Data = $data; File = '' }
        }
        'monitors' {
            $data = [ordered]@{ monitors = (Get-Monitors); virtual = (Get-VirtualScreenInfo) }
            return @{ Data = $data; File = '' }
        }
        'screenshot' {
            $shot = Invoke-Screenshot $Cmd
            return @{ Data = $shot.data; File = $shot.file }
        }
        'move' {
            if ($null -eq $Cmd.x -or $null -eq $Cmd.y) { throw "x, y 좌표가 필요해요." }
            $x = [int]$Cmd.x
            $y = [int]$Cmd.y
            [PcBridgeNative]::MoveTo($x, $y)
            Start-Sleep -Milliseconds 30
            return @{ Data = [ordered]@{ x = $x; y = $y; cursor = [PcBridgeNative]::CursorPos() }; File = '' }
        }
        'click' {
            $btn = 'left'
            if ($Cmd.button) { $btn = "$($Cmd.button)".ToLower() }
            $count = 1
            if ($null -ne $Cmd.count -and "$($Cmd.count)" -ne '') { $count = [int]$Cmd.count }
            if ($count -lt 1) { $count = 1 }
            if ($count -gt 5) { $count = 5 }
            if ($null -ne $Cmd.x -and $null -ne $Cmd.y) {
                [PcBridgeNative]::MoveTo([int]$Cmd.x, [int]$Cmd.y)
                Start-Sleep -Milliseconds 60
            }
            for ($i = 0; $i -lt $count; $i++) {
                [PcBridgeNative]::MouseButton($btn, $true)
                Start-Sleep -Milliseconds 40
                [PcBridgeNative]::MouseButton($btn, $false)
                if ($i -lt ($count - 1)) { Start-Sleep -Milliseconds 70 }
            }
            return @{ Data = [ordered]@{ button = $btn; count = $count; cursor = [PcBridgeNative]::CursorPos() }; File = '' }
        }
        'drag' {
            if ($null -eq $Cmd.x1 -or $null -eq $Cmd.y1 -or $null -eq $Cmd.x2 -or $null -eq $Cmd.y2) { throw "x1, y1, x2, y2 좌표가 필요해요." }
            $x1 = [int]$Cmd.x1; $y1 = [int]$Cmd.y1; $x2 = [int]$Cmd.x2; $y2 = [int]$Cmd.y2
            $btn = 'left'
            if ($Cmd.button) { $btn = "$($Cmd.button)".ToLower() }
            $ms = 400
            if ($null -ne $Cmd.ms -and "$($Cmd.ms)" -ne '') { $ms = [int]$Cmd.ms }
            if ($ms -lt 60) { $ms = 60 }
            if ($ms -gt 5000) { $ms = 5000 }
            [PcBridgeNative]::MoveTo($x1, $y1)
            Start-Sleep -Milliseconds 80
            [PcBridgeNative]::MouseButton($btn, $true)
            Start-Sleep -Milliseconds 80
            $steps = [int]($ms / 20)
            if ($steps -lt 5) { $steps = 5 }
            for ($i = 1; $i -le $steps; $i++) {
                $px = [int][Math]::Round($x1 + ($x2 - $x1) * $i / $steps)
                $py = [int][Math]::Round($y1 + ($y2 - $y1) * $i / $steps)
                [PcBridgeNative]::MoveTo($px, $py)
                Start-Sleep -Milliseconds 20
            }
            Start-Sleep -Milliseconds 80
            [PcBridgeNative]::MouseButton($btn, $false)
            return @{ Data = [ordered]@{ from = "$x1,$y1"; to = "$x2,$y2"; cursor = [PcBridgeNative]::CursorPos() }; File = '' }
        }
        'scroll' {
            $dy = 0
            if ($null -ne $Cmd.dy -and "$($Cmd.dy)" -ne '') { $dy = [int]$Cmd.dy }
            $dx = 0
            if ($null -ne $Cmd.dx -and "$($Cmd.dx)" -ne '') { $dx = [int]$Cmd.dx }
            if ($null -ne $Cmd.x -and $null -ne $Cmd.y) {
                [PcBridgeNative]::MoveTo([int]$Cmd.x, [int]$Cmd.y)
                Start-Sleep -Milliseconds 60
            }
            [PcBridgeNative]::Wheel($dy, $dx)
            return @{ Data = [ordered]@{ dy = $dy; dx = $dx; cursor = [PcBridgeNative]::CursorPos() }; File = '' }
        }
        'type' {
            $d = Invoke-TypeText $Cmd
            return @{ Data = $d; File = '' }
        }
        'key' {
            $keys = ''
            if ($null -ne $Cmd.keys) { $keys = [string]$Cmd.keys }
            elseif ($null -ne $Cmd.key) { $keys = [string]$Cmd.key }
            if ($keys.Trim() -eq '') { throw "누를 키(keys)가 필요해요." }
            $combos = @()
            foreach ($c in $keys.Split(',')) {
                $t = $c.Trim()
                if ($t -ne '') { $combos += $t }
            }
            foreach ($c in $combos) {
                Send-KeyCombo $c
                Start-Sleep -Milliseconds 60
            }
            return @{ Data = [ordered]@{ keys = $combos }; File = '' }
        }
        'open' {
            $target = ''
            if ($null -ne $Cmd.target) { $target = [string]$Cmd.target }
            if ($target.Trim() -eq '') { throw "열 대상(target)이 필요해요." }
            if ($null -ne $Cmd.args -and "$($Cmd.args)" -ne '') {
                Start-Process -FilePath $target -ArgumentList ([string]$Cmd.args)
            } else {
                Start-Process -FilePath $target
            }
            return @{ Data = [ordered]@{ opened = $target }; File = '' }
        }
        'wait' {
            $sec = 1.0
            if ($null -ne $Cmd.seconds -and "$($Cmd.seconds)" -ne '') { $sec = [double]$Cmd.seconds }
            if ($sec -lt 0) { $sec = 0 }
            if ($sec -gt 60) { $sec = 60 }
            Start-Sleep -Milliseconds ([int]($sec * 1000))
            return @{ Data = [ordered]@{ waited = $sec }; File = '' }
        }
        'lock' {
            $ok = [PcBridgeNative]::Lock()
            return @{ Data = [ordered]@{ locked = [bool]$ok }; File = '' }
        }
        'batch' {
            $steps = @()
            if ($null -ne $Cmd.steps) { $steps = @($Cmd.steps) }
            $arr = @()
            $n = 0
            foreach ($st in $steps) {
                $n++
                try {
                    $o = Invoke-PcCommand $st
                } catch {
                    throw "단계 $n($($st.cmd)) 실패: $($_.Exception.Message)"
                }
                $arr += @{ step = "$($st.cmd)"; data = $o.Data }
            }
            $data = [ordered]@{ count = $arr.Count; results = $arr }
            $batchFile = ''
            if ($null -ne $Cmd.shot -and "$($Cmd.shot)" -ne 'False' -and "$($Cmd.shot)" -ne '') {
                $shotCmd = $Cmd.shot
                if ($shotCmd -is [bool]) { $shotCmd = [pscustomobject]@{ monitor = '1'; maxw = 1280; quality = 75 } }
                $shot = Invoke-Screenshot $shotCmd
                $data['shot'] = $shot.data
                $batchFile = $shot.file
            }
            return @{ Data = $data; File = $batchFile }
        }
    }
    throw "모르는 명령이에요: $name"
}

# ---------------------------------------------------------------------------
# 받은 메시지 처리
# ---------------------------------------------------------------------------
function Handle-MessageJson {
    param([string]$JsonText)
    $msg = $null
    try { $msg = $JsonText | ConvertFrom-Json } catch { return }
    if ($null -eq $msg) { return }
    if ($msg.event -ne 'message') { return }
    if ($msg.id) { $script:LastId = [string]$msg.id }
    if (-not $msg.message) { return }

    $cmd = $null
    try { $cmd = $msg.message | ConvertFrom-Json } catch { return }
    if ($null -eq $cmd -or $null -eq $cmd.cmd) { return }

    $id = ''
    if ($null -ne $cmd.id) { $id = [string]$cmd.id }
    if ($id -ne '') {
        if ($script:Seen.ContainsKey($id)) { return }
        $script:Seen[$id] = 1
        if ($script:Seen.Count -gt 300) { $script:Seen = @{}; $script:Seen[$id] = 1 }
    }
    $script:CurrentId = $id

    Write-Log ("명령 받음: " + $cmd.cmd) 'White'

    $result = [ordered]@{ re = $id; ok = $true; data = [ordered]@{} }
    $file = ''
    try {
        $out = Invoke-PcCommand $cmd
        $result.data = $out.Data
        $file = [string]$out.File
    } catch {
        $result.ok = $false
        $result.Remove('data')
        $result.error = $_.Exception.Message
        Write-Log ("실패: " + $_.Exception.Message) 'DarkYellow'
    }

    try {
        Send-Message (ConvertTo-AsciiJson $result) $file
    } catch {
        Write-Log ("결과를 보내지 못했어요: " + $_.Exception.Message) 'DarkYellow'
    }

    if ($file -ne '') {
        try { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue } catch { }
    }
    if ($result.ok) { Write-Log ("  완료: " + $cmd.cmd) 'DarkGray' }
}

# ---------------------------------------------------------------------------
# 시작
# ---------------------------------------------------------------------------
$flat = Get-RoomCode
$code = Format-RoomCode $flat
$script:TopicCmd = "pcb-$flat-c"
$script:TopicRes = "pcb-$flat-r"
$script:LastId = [string][DateTimeOffset]::UtcNow.ToUnixTimeSeconds()

Write-Host ''
Write-Host '  ==================================================' -ForegroundColor Cyan
Write-Host '     피클 PC 브리지가 준비됐어요!' -ForegroundColor Cyan
Write-Host ''
Write-Host ("     연결 코드:  " + $code) -ForegroundColor Yellow
Write-Host '  ==================================================' -ForegroundColor Cyan
Write-Host ''
Write-Host '  1) 연결 코드를 복사해서 피클과의 채팅에 붙여넣어 보내세요.'
Write-Host '     (복사도 자동으로 됐어요. Ctrl+V 로 붙여넣으면 됩니다.)'
Write-Host '  2) 피클이 보낸 명령은 여기에 하나씩 표시됩니다.'
Write-Host '  3) 끄려면 이 검은 창을 닫으면 됩니다.'
Write-Host ''

try { Set-Clipboard -Value $code } catch { }

try {
    $hello = [ordered]@{
        bridge = 'hello'
        version = $Version
        host = $env:COMPUTERNAME
        screens = [System.Windows.Forms.Screen]::AllScreens.Count
        time = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    }
    Send-Message (ConvertTo-AsciiJson $hello)
} catch {
    Write-Log ("처음 연결 확인 실패(곧 다시 시도합니다): " + $_.Exception.Message) 'DarkYellow'
}

$backoff = 2
$conn = $null

while ($true) {
    try {
        $url = "$RelayBase/$($script:TopicCmd)/sse?since=$($script:LastId)"
        $req = [System.Net.HttpWebRequest][System.Net.WebRequest]::Create($url)
        $req.Method = 'GET'
        $req.Timeout = 15000
        $req.ReadWriteTimeout = 80000
        $req.KeepAlive = $true
        $req.Accept = 'text/event-stream'
        $resp = $req.GetResponse()
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $conn = @{ Response = $resp; Reader = $reader }
        $backoff = 2
        try { [Console]::Title = '피클 PC 브리지 — 연결됨' } catch { }
        Write-Log '피클과 연결됐어요. 명령을 기다리는 중...' 'Green'

        while ($true) {
            $line = $reader.ReadLine()
            if ($null -eq $line) { break }
            if ($line.StartsWith('data:')) {
                $payload = $line.Substring(5).Trim()
                if ($payload -ne '') { Handle-MessageJson $payload }
            }
        }
        Write-Log '연결이 잠시 끊겨서 다시 연결합니다...' 'DarkYellow'
    } catch {
        Write-Log ('연결이 잠시 끊겨서 다시 연결합니다... (' + $_.Exception.Message + ')') 'DarkYellow'
    }

    if ($conn -ne $null) {
        try { $conn.Reader.Dispose() } catch { }
        try { $conn.Response.Close() } catch { }
        $conn = $null
    }
    try { [Console]::Title = '피클 PC 브리지 — 연결 중...' } catch { }

    Start-Sleep -Seconds $backoff
    if ($backoff -lt 8) { $backoff = $backoff + 2 }
}
