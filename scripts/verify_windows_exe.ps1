#Requires -Version 7.0
param(
    [Parameter(Mandatory = $true)]
    [string]$Executable
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class MeterSmokeNative
{
    [StructLayout(LayoutKind.Sequential)]
    public struct Point { public int x; public int y; }
    private delegate bool EnumCallback(IntPtr window, IntPtr context);

    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumCallback callback, IntPtr context);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int length);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string className, string title);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr window, int id);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(Point point);
    [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr window, ref Point point);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr window, uint message, UIntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "SendMessageW")] public static extern IntPtr SetText(IntPtr window, uint message, IntPtr wParam, string text);

    public static uint ProcessId(IntPtr window)
    {
        uint id;
        GetWindowThreadProcessId(window, out id);
        return id;
    }

    public static IntPtr FindWindow(int processId, string title, IntPtr excluded)
    {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, context) =>
        {
            if (window == excluded || ProcessId(window) != processId || !IsWindowVisible(window))
                return true;
            var text = new StringBuilder(1024);
            GetWindowText(window, text, text.Capacity);
            if (text.ToString() != title)
                return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }
}
'@

function Wait-Window(
    [int]$ProcessId, [string]$Title, [int]$Seconds = 30, [IntPtr]$Exclude = [IntPtr]::Zero
) {
    $process = Get-Process -Id $ProcessId
    $null = $process.Handle
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $handle = [MeterSmokeNative]::FindWindow($ProcessId, $Title, $Exclude)
        if ($handle -ne [IntPtr]::Zero) {
            return [System.Windows.Automation.AutomationElement]::FromHandle($handle)
        }
        if ($process.HasExited) {
            throw "画面「$Title」の表示前にプロセス $ProcessId が終了しました: 終了コード $($process.ExitCode)"
        }
        Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "プロセス $ProcessId の画面「$Title」を確認できませんでした。"
}

function Find-Name(
    [System.Windows.Automation.AutomationElement]$Parent,
    [string]$Name,
    [System.Windows.Automation.ControlType]$Type
) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name
    )
    $items = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    foreach ($item in $items) {
        if ($null -eq $Type -or $item.Current.ControlType -eq $Type) {
            return $item
        }
    }
    throw "操作部品「$Name」が見つかりません。"
}

function Has-Name(
    [System.Windows.Automation.AutomationElement]$Parent,
    [string]$Name,
    [System.Windows.Automation.ControlType]$Type
) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name
    )
    $items = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    foreach ($item in $items) {
        if ($item.Current.ControlType -eq $Type) {
            return $true
        }
    }
    return $false
}

# Qt は非表示の部品を UI Automation に公開しないため、名前の有無で表示を判定する。
function Assert-NoMailEntry([System.Windows.Automation.AutomationElement]$Parent, [string]$Context) {
    $items = $Parent.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    foreach ($item in $items) {
        $name = $item.Current.Name
        if ($name -and ($name.Contains('メール送付') -or $name.Contains('Thunderbird') -or $name.Contains('送付済み'))) {
            throw "メール送付が無効の exe の$Context にメール送付の入口があります: $name"
        }
    }
}

function Test-ExclusiveFileOpen([string]$Path) {
    try {
        $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        $stream.Dispose()
        return $true
    } catch [System.IO.IOException] {
        if (($_.Exception.HResult -band 0xFFFF) -in @(32, 33)) {
            return $false
        }
        throw
    }
}

function Find-IdSuffix(
    [System.Windows.Automation.AutomationElement]$Parent,
    [string]$Suffix
) {
    $items = $Parent.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    foreach ($item in $items) {
        if ($item.Current.AutomationId.EndsWith($Suffix, [StringComparison]::Ordinal)) {
            return $item
        }
    }
    throw "操作部品の ID「$Suffix」が見つかりません。"
}

function Find-ComboNextToLabel(
    [System.Windows.Automation.AutomationElement]$Parent,
    [string]$Label
) {
    $labelElement = Find-Name $Parent $Label ([System.Windows.Automation.ControlType]::Text)
    $labelRectangle = $labelElement.Current.BoundingRectangle
    $labelCenterY = $labelRectangle.Top + $labelRectangle.Height / 2
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ComboBox
    )
    $combos = $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    $closest = $null
    $closestDistance = [double]::PositiveInfinity
    foreach ($combo in $combos) {
        $rectangle = $combo.Current.BoundingRectangle
        $distance = [Math]::Abs($labelCenterY - ($rectangle.Top + $rectangle.Height / 2))
        if ($distance -lt $closestDistance) {
            $closest = $combo
            $closestDistance = $distance
        }
    }
    if ($null -eq $closest) {
        throw "ラベル「$Label」に対応するコンボボックスが見つかりません。"
    }
    return $closest
}

function Select-ComboItem(
    [System.Windows.Automation.AutomationElement]$Combo,
    [string]$ItemName,
    [int]$ProcessId
) {
    $expand = $Combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    $expand.Expand()
    $condition = [System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty,
            $ProcessId
        ),
        [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ListItem
        ),
        [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::NameProperty,
            $ItemName
        )
    )
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    $item = $null
    do {
        $item = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst(
            [System.Windows.Automation.TreeScope]::Descendants, $condition
        )
        if ($null -eq $item) {
            Start-Sleep -Milliseconds 100
        }
    } while ($null -eq $item -and [DateTime]::UtcNow -lt $deadline)
    if ($null -eq $item) {
        throw "コンボボックスの選択肢「$ItemName」が見つかりません。"
    }
    Send-PopupClick $item
    $value = $Combo.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ($value.Current.Value -ne $ItemName -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if ($value.Current.Value -ne $ItemName) {
        throw "コンボボックスで「$ItemName」を選択できませんでした。"
    }
}

function Send-Click(
    [IntPtr]$Window,
    [System.Windows.Automation.AutomationElement]$Element,
    [int]$OffsetX = -1
) {
    if (-not $Element.Current.IsEnabled) {
        throw "操作部品「$($Element.Current.Name)」が無効です。"
    }
    if ([MeterSmokeNative]::ProcessId($Window) -ne $Element.Current.ProcessId) {
        throw '操作先のプロセスが一致しません。'
    }
    $rectangle = $Element.Current.BoundingRectangle
    if ($rectangle.IsEmpty) {
        throw "操作部品「$($Element.Current.Name)」の位置を取得できません。"
    }
    $point = [MeterSmokeNative+Point]::new()
    $point.x = if ($OffsetX -ge 0) { [int]($rectangle.Left + $OffsetX) } else { [int]($rectangle.Left + $rectangle.Width / 2) }
    $point.y = [int]($rectangle.Top + $rectangle.Height / 2)
    if (-not [MeterSmokeNative]::ScreenToClient($Window, [ref]$point)) {
        throw 'クリック位置を変換できません。'
    }
    $position = [IntPtr](($point.y -shl 16) -bor ($point.x -band 0xffff))
    if (
        -not [MeterSmokeNative]::PostMessage($Window, 0x0200, [UIntPtr]::Zero, $position) -or
        -not [MeterSmokeNative]::PostMessage($Window, 0x0201, [UIntPtr]1, $position) -or
        -not [MeterSmokeNative]::PostMessage($Window, 0x0202, [UIntPtr]::Zero, $position)
    ) {
        throw "操作部品「$($Element.Current.Name)」をクリックできません。"
    }
}

function Select-ApplicationTile(
    [System.Windows.Automation.AutomationElement]$Selection,
    [string]$ApplicationName
) {
    $tile = Find-Name $Selection $ApplicationName ([System.Windows.Automation.ControlType]::CheckBox)
    Send-Click ([IntPtr]$Selection.Current.NativeWindowHandle) $tile
}

function Send-PopupClick([System.Windows.Automation.AutomationElement]$Element) {
    $rectangle = $Element.Current.BoundingRectangle
    $point = [MeterSmokeNative+Point]::new()
    $point.x = [int]($rectangle.Left + $rectangle.Width / 2)
    $point.y = [int]($rectangle.Top + $rectangle.Height / 2)
    $window = [MeterSmokeNative]::WindowFromPoint($point)
    if ($window -eq [IntPtr]::Zero) {
        throw 'ポップアップの操作先を取得できません。'
    }
    Send-Click $window $Element
}

function Open-FileAction(
    [System.Windows.Automation.AutomationElement]$Main,
    [string]$Name
) {
    $menu = Find-Name $Main 'ファイル' ([System.Windows.Automation.ControlType]::MenuItem)
    Send-Click ([IntPtr]$Main.Current.NativeWindowHandle) $menu
    Start-Sleep -Milliseconds 150
    $action = Find-Name $Main $Name ([System.Windows.Automation.ControlType]::MenuItem)
    Send-PopupClick $action
}

function Close-Notice([System.Windows.Automation.AutomationElement]$Notice) {
    $title = $Notice.Current.Name
    $handle = [IntPtr]$Notice.Current.NativeWindowHandle
    $button = Find-Name $Notice 'OK' ([System.Windows.Automation.ControlType]::Button)
    Send-Click $handle $button
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ([MeterSmokeNative]::IsWindowVisible($handle) -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if ([MeterSmokeNative]::IsWindowVisible($handle)) {
        throw "通知「$title」を閉じられませんでした。"
    }
}

function Assert-NoticeContains(
    [System.Windows.Automation.AutomationElement]$Notice, [string]$Text
) {
    $items = $Notice.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    if (-not ($items | Where-Object { $_.Current.Name.Contains($Text) })) {
        throw "通知に期待する内容がありません: $Text"
    }
}

function Save-FileDialog(
    [System.Windows.Automation.AutomationElement]$Dialog,
    [string]$Path
) {
    $hostControl = Find-IdSuffix $Dialog 'FileNameControlHost'
    $edit = [MeterSmokeNative]::FindWindowEx(
        [IntPtr]$hostControl.Current.NativeWindowHandle, [IntPtr]::Zero, 'Edit', $null
    )
    $save = [MeterSmokeNative]::GetDlgItem([IntPtr]$Dialog.Current.NativeWindowHandle, 1)
    if ($edit -eq [IntPtr]::Zero -or $save -eq [IntPtr]::Zero) {
        throw '保存ダイアログのファイル名欄または保存ボタンが見つかりません。'
    }
    if ([MeterSmokeNative]::SetText($edit, 0x000C, [IntPtr]::Zero, $Path) -eq [IntPtr]::Zero) {
        throw '保存先を設定できません。'
    }
    if (-not [MeterSmokeNative]::PostMessage($save, 0x00F5, [UIntPtr]::Zero, [IntPtr]::Zero)) {
        throw '保存ボタンを操作できません。'
    }
}

function Wait-LockProcess([string]$DataDirectory, [int]$PreviousProcessId = 0) {
    $lock = Join-Path $DataDirectory 'app.lock'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    do {
        if (Test-Path -LiteralPath $lock) {
            try {
                $line = Get-Content -LiteralPath $lock -TotalCount 1 -ErrorAction Stop
                if ($null -ne $line) {
                    $id = 0
                    if ([int]::TryParse($line, [ref]$id) -and $id -gt 0 -and $id -ne $PreviousProcessId) {
                        return $id
                    }
                }
            }
            catch [System.IO.IOException] {
                Start-Sleep -Milliseconds 100
            }
            catch [System.Management.Automation.ItemNotFoundException] {
                Start-Sleep -Milliseconds 100
            }
        }
        Start-Sleep -Milliseconds 200
    } while ([DateTime]::UtcNow -lt $deadline)
    throw '一時保存先のロックから起動プロセスを確認できませんでした。'
}

function Check-DatabasePath([int]$ProcessId, [string]$Expected) {
    Open-MeterReading $ProcessId
    $main = Wait-Window $ProcessId '建物管理 mini'
    Open-FileAction $main 'データベースの保存先'
    $notice = Wait-Window $ProcessId 'データベースの保存先'
    $null = Find-Name $notice $Expected ([System.Windows.Automation.ControlType]::Text)
    Close-Notice $notice
}

function Open-MeterReading([int]$ProcessId) {
    $hostWindow = Wait-Window $ProcessId '建物管理 mini'
    $hostWindow.GetCurrentPattern(
        [System.Windows.Automation.WindowPattern]::Pattern
    ).SetWindowVisualState([System.Windows.Automation.WindowVisualState]::Maximized)
    if (Has-Name $hostWindow 'スマホ検針' ([System.Windows.Automation.ControlType]::Button)) {
        return
    }
    $null = Find-Name $hostWindow 'シフト管理' ([System.Windows.Automation.ControlType]::CheckBox)
    Select-ApplicationTile $hostWindow '検針'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (
        -not (Has-Name $hostWindow 'スマホ検針' ([System.Windows.Automation.ControlType]::Button)) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Has-Name $hostWindow 'スマホ検針' ([System.Windows.Automation.ControlType]::Button))) {
        throw 'アプリ選択後に検針画面が表示されませんでした。'
    }
}

function Check-Timezone([int]$ProcessId, [string]$Expected) {
    Open-MeterReading $ProcessId
    $main = Wait-Window $ProcessId '建物管理 mini'
    $button = Find-Name $main '設定' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$main.Current.NativeWindowHandle) $button
    $dialog = Wait-Window $ProcessId '設定'
    $null = Find-Name $dialog $Expected ([System.Windows.Automation.ControlType]::Text)
    $dialog.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
}

function Invoke-ProjectPython([string[]]$Arguments) {
    & uv run --locked --no-sync python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "検証用 Python コマンドが失敗しました: 終了コード $LASTEXITCODE"
    }
}

function Register-Process([int]$ProcessId) {
    $null = $unverifiedProcesses.Add($ProcessId)
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    $observedPath = $null
    do {
        $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
        if ($null -eq $process) {
            $null = $unverifiedProcesses.Remove($ProcessId)
            throw "プロセス $ProcessId が確認前に終了しました。"
        }
        $observedPath = $process.Path
        if ($observedPath -eq $exePath) {
            $processes[$ProcessId] = $process.StartTime.ToUniversalTime()
            $null = $unverifiedProcesses.Remove($ProcessId)
            return
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "プロセス $ProcessId の実行ファイルを確認できませんでした: $observedPath (指定: $exePath)"
}

function Open-SelectionBackup([int]$ProcessId) {
    $selection = Wait-Window $ProcessId '建物管理 mini'
    $button = Find-Name $selection 'バックアップ・復元' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$selection.Current.NativeWindowHandle) $button
    Wait-Window $ProcessId 'バックアップ・復元'
}

function Save-Bundle(
    [System.Windows.Automation.AutomationElement]$Dialog, [string]$Path
) {
    $processId = $Dialog.Current.ProcessId
    $button = Find-Name $Dialog 'ZIP バックアップを保存' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$Dialog.Current.NativeWindowHandle) $button
    $save = Wait-Window $processId 'ZIP バックアップを保存'
    Save-FileDialog $save $Path
    $notice = Wait-Window $processId 'バックアップ'
    Assert-NoticeContains $notice 'ZIP を保存しました。'
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "ZIP バックアップが保存されませんでした: $Path"
    }
    Close-Notice $notice
}

function Start-RestoreInspection(
    [System.Windows.Automation.AutomationElement]$Dialog, [string]$Path
) {
    $source = Find-IdSuffix $Dialog 'bundleRestoreSource'
    $source.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($Path)
    $button = Find-Name $Dialog '復元候補を検査' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$Dialog.Current.NativeWindowHandle) $button
}

function Assert-RestoreRejected(
    [System.Windows.Automation.AutomationElement]$Dialog, [string]$Path, [string]$Reason
) {
    Start-RestoreInspection $Dialog $Path
    $notice = Wait-Window $Dialog.Current.ProcessId 'バックアップ・復元' -Exclude ([IntPtr]$Dialog.Current.NativeWindowHandle)
    Assert-NoticeContains $notice $Reason
    Close-Notice $notice
    $button = Find-Name $Dialog '内容を確認して復元' ([System.Windows.Automation.ControlType]::Button)
    if ($button.Current.IsEnabled) {
        throw "拒否された復元候補を確定できます: $Path"
    }
}

function Assert-RestorePreview(
    [System.Windows.Automation.AutomationElement]$Dialog,
    [string]$IdSuffix,
    [string[]]$ExpectedText
) {
    $preview = Find-IdSuffix $Dialog $IdSuffix
    $previewText = $preview.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
    foreach ($text in $ExpectedText) {
        if (-not $previewText.Contains($text)) {
            throw "復元候補の表示に期待する内容がありません: $text"
        }
    }
}

function Confirm-Restore(
    [System.Windows.Automation.AutomationElement]$Confirmation,
    [string]$DataDirectory,
    [string[]]$ExpectedNotice
) {
    $previousId = $Confirmation.Current.ProcessId
    $yes = Find-Name $Confirmation 'Yes' ([System.Windows.Automation.ControlType]::Button)
    $previousProcess = Get-Process -Id $previousId
    $null = $previousProcess.Handle
    $script:restorePending = @{ DataDirectory = $DataDirectory; PreviousId = $previousId }
    Send-Click ([IntPtr]$Confirmation.Current.NativeWindowHandle) $yes
    try {
        $restartedId = Wait-LockProcess $DataDirectory $previousId
    }
    catch {
        if ($previousProcess.HasExited) {
            throw "復元後の再起動を確認できません: 元のプロセスの終了コード $($previousProcess.ExitCode)。$($_.Exception.Message)"
        }
        throw
    }
    Register-Process $restartedId
    $script:restorePending = $null

    $notice = Wait-Window $restartedId '復元が完了しました'
    Assert-NoticeContains $notice 'アプリ選択画面を起動しました。'
    foreach ($text in $ExpectedNotice) {
        Assert-NoticeContains $notice $text
    }
    Close-Notice $notice
    $selection = Wait-Window $restartedId '建物管理 mini'
    $null = Find-Name $selection '検針' ([System.Windows.Automation.ControlType]::CheckBox)
    $null = Find-Name $selection '業務日誌' ([System.Windows.Automation.ControlType]::CheckBox)
    $null = Find-Name $selection 'シフト管理' ([System.Windows.Automation.ControlType]::CheckBox)
    $null = Find-Name $selection '共通設定' ([System.Windows.Automation.ControlType]::Button)
    $null = Find-Name $selection 'バックアップ・復元' ([System.Windows.Automation.ControlType]::Button)
    if (Has-Name $selection 'スマホ検針' ([System.Windows.Automation.ControlType]::Button)) {
        throw 'アプリ選択画面ではなく検針画面が開きました。'
    }
    return $restartedId
}

function Restore-Bundle(
    [System.Windows.Automation.AutomationElement]$Dialog,
    [string]$Path,
    [string]$DataDirectory,
    [string[]]$ExpectedPreview,
    [switch]$WithoutAutomaticBackup
) {
    $previousId = $Dialog.Current.ProcessId
    Start-RestoreInspection $Dialog $Path
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, '内容を確認して復元'
    )
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $button = $null
    $lineageHandled = $false
    while ($null -eq $button -or -not $button.Current.IsEnabled) {
        $lineageHandle = [MeterSmokeNative]::FindWindow(
            $previousId, '復元する系統の確認', [IntPtr]::Zero
        )
        if ($lineageHandle -ne [IntPtr]::Zero) {
            if (-not $lineageHandled) {
                $lineage = [System.Windows.Automation.AutomationElement]::FromHandle($lineageHandle)
                $separate = Find-Name $lineage '別系統として復元' ([System.Windows.Automation.ControlType]::Button)
                Send-Click $lineageHandle $separate
                $lineageHandled = $true
            }
        } else {
            $matches = $Dialog.FindAll(
                [System.Windows.Automation.TreeScope]::Descendants, $condition
            )
            foreach ($match in $matches) {
                if ($match.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button) {
                    $button = $match
                    break
                }
            }
        }
        if ([DateTime]::UtcNow -ge $deadline) {
            $logPath = Join-Path $DataDirectory 'logs\app.log'
            $logDetails = if (Test-Path -LiteralPath $logPath) {
                (Get-Content -LiteralPath $logPath -Tail 60) -join [Environment]::NewLine
            } else {
                'アプリログがありません。'
            }
            throw "復元候補の検査が完了しませんでした: $Path`n$logDetails"
        }
        if ($null -eq $button -or -not $button.Current.IsEnabled) {
            Start-Sleep -Milliseconds 200
        }
    }
    Assert-RestorePreview $Dialog 'bundleRestorePreview' $ExpectedPreview
    Send-Click ([IntPtr]$Dialog.Current.NativeWindowHandle) $button
    $confirmation = Wait-Window $previousId '復元の最終確認'
    $backupNotice = if ($WithoutAutomaticBackup) { '安全保全先:' } else { '自動保全 ZIP:' }
    Confirm-Restore $confirmation $DataDirectory @($backupNotice)
}

function Select-LastComboItem(
    [System.Windows.Automation.AutomationElement]$Dialog,
    [System.Windows.Automation.AutomationElement]$Combo,
    [string]$ItemName
) {
    $expand = $Combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    if ($expand.Current.ExpandCollapseState -eq [System.Windows.Automation.ExpandCollapseState]::Expanded) {
        $expand.Collapse()
    }
    $Combo.SetFocus()
    # End キーを検証中のダイアログだけに送り、コンボボックスの選択結果を照合する。
    if (-not [MeterSmokeNative]::PostMessage(
        [IntPtr]$Dialog.Current.NativeWindowHandle, 0x0100, [UIntPtr]0x23, [IntPtr]::Zero
    )) {
        throw "「$ItemName」を選択するキーを送れません。"
    }
    $value = $Combo.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ($value.Current.Value -ne $ItemName -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if ($value.Current.Value -ne $ItemName) {
        throw "「$ItemName」を選択できませんでした。"
    }
}

function Get-StaffCellEditor(
    [IntPtr]$Window,
    [System.Windows.Automation.AutomationElement]$Cell,
    [System.Windows.Automation.ControlType]$Type
) {
    # Qt は表の UIA ツリーにセル内の編集部品を出さないため、セルからフォーカスを取得する。
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    $rectangle = $Cell.Current.BoundingRectangle
    do {
        Start-Sleep -Milliseconds 200
        $previousRectangle = $rectangle
        $rectangle = $Cell.Current.BoundingRectangle
    } while ($rectangle -ne $previousRectangle -and [DateTime]::UtcNow -lt $deadline)
    # フォーカス取得はフォアグラウンドの状態に左右されるため、クリックから再試行する。
    $editor = $null
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        Send-Click $Window $Cell
        $deadline = [DateTime]::UtcNow.AddSeconds(5)
        do {
            $editor = [System.Windows.Automation.AutomationElement]::FocusedElement
            if (
                $null -ne $editor -and $editor.Current.ProcessId -eq $Cell.Current.ProcessId -and
                $editor.Current.ControlType -eq $Type -and $rectangle.IntersectsWith($editor.Current.BoundingRectangle)
            ) {
                return $editor
            }
            Start-Sleep -Milliseconds 100
        } while ([DateTime]::UtcNow -lt $deadline)
    }
    $focused = if ($null -eq $editor) {
        'なし'
    }
    else {
        "$($editor.Current.ControlType.ProgrammaticName) $($editor.Current.BoundingRectangle) プロセス $($editor.Current.ProcessId)"
    }
    throw "担当者照合のセルで操作部品「$($Type.ProgrammaticName)」を確認できませんでした。セル: $rectangle、フォーカス: $focused"
}

function Restore-LegacyDatabase(
    [System.Windows.Automation.AutomationElement]$Dialog,
    [string]$Path,
    [string]$DataDirectory
) {
    $processId = $Dialog.Current.ProcessId
    Start-RestoreInspection $Dialog $Path
    $wizard = Wait-Window $processId '旧検針 DB の復元'
    $handle = [IntPtr]$wizard.Current.NativeWindowHandle
    $next = Find-Name $wizard '次へ' ([System.Windows.Automation.ControlType]::Button)
    $comboType = [System.Windows.Automation.ControlType]::ComboBox
    $comboCondition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $comboType
    )
    $series = $wizard.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $comboCondition)
    if ($null -eq $series) {
        throw '系統の選択欄が見つかりません。'
    }
    Select-LastComboItem $wizard $series '別系統として復元'
    Send-Click $handle $next
    $table = Find-IdSuffix $wizard 'legacyRestoreStaffTable'
    $grid = $table.GetCurrentPattern([System.Windows.Automation.GridPattern]::Pattern)
    for ($row = 0; $row -lt 2; $row++) {
        $staff = Get-StaffCellEditor $handle ($grid.GetItem($row, 4)) $comboType
        Select-LastComboItem $wizard $staff '新規追加'
        $name = Get-StaffCellEditor $handle ($grid.GetItem($row, 5)) ([System.Windows.Automation.ControlType]::Edit)
        $name.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($grid.GetItem($row, 1).Current.Name)
    }
    Send-Click $handle $next
    $adopt = Find-Name $wizard '旧 DB の業務タイムゾーンを採用する' ([System.Windows.Automation.ControlType]::CheckBox)
    $adopt.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle()
    Send-Click $handle $next

    $restore = Find-Name $wizard '復元を実行' ([System.Windows.Automation.ControlType]::Button)
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (-not $restore.Current.IsEnabled -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 200
    }
    Assert-RestorePreview $wizard 'legacyRestorePreview' @(
        '旧 DB スキーマ: v6', '系統: 別系統', '山田 → 新規追加', '佐藤 → 新規追加',
        '置換する DB: common、meter-reading', '自動保全先:'
    )
    $restore.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    $confirmation = Wait-Window $processId '旧検針 DB の最終確認'
    Confirm-Restore $confirmation $DataDirectory @('自動保全 ZIP:', '系統の扱い: 別系統', '追加した担当者: 2 名')
}

function Close-Host([int]$ProcessId) {
    $process = Get-Process -Id $ProcessId
    $null = $process.Handle
    $hostWindow = Wait-Window $ProcessId '建物管理 mini'
    if (-not [MeterSmokeNative]::PostMessage(
        [IntPtr]$hostWindow.Current.NativeWindowHandle, 0x0010, [UIntPtr]::Zero, [IntPtr]::Zero
    )) {
        throw '検証中の exe に終了を要求できませんでした。'
    }
    if (-not $process.WaitForExit(30000)) {
        throw '検証中の exe が終了しませんでした。'
    }
    if ($process.ExitCode -ne 0) {
        throw "検証中の exe が正常に終了しませんでした: 終了コード $($process.ExitCode)"
    }
}

function Invoke-InitialMigration(
    [int]$ProcessId,
    [bool]$ExpectConfirmation,
    [switch]$ThroughCommonSettings
) {
    $selection = Wait-Window $ProcessId '建物管理 mini'
    if ($ThroughCommonSettings) {
        $button = Find-Name $selection '共通設定' ([System.Windows.Automation.ControlType]::Button)
        Send-Click ([IntPtr]$selection.Current.NativeWindowHandle) $button
    } else {
        Select-ApplicationTile $selection '検針'
    }
    if ($ExpectConfirmation) {
        $confirmation = Wait-Window $ProcessId '旧データの移行'
        $yes = Find-Name $confirmation 'Yes' ([System.Windows.Automation.ControlType]::Button)
        Send-Click ([IntPtr]$confirmation.Current.NativeWindowHandle) $yes
    }
    $notice = Wait-Window $ProcessId '初回移行が完了しました' 90
    $expectedText = if ($ExpectConfirmation) { '*旧 DB と旧バックアップは変更していません*' } else { '*移行前の検針 DB を次の場所へ保全しています*' }
    $items = $notice.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    if (-not ($items | Where-Object { $_.Current.Name -like $expectedText })) {
        throw '初回移行の完了通知に期待する内容がありません。'
    }
    Close-Notice $notice
    if ($ThroughCommonSettings) {
        $settings = Wait-Window $ProcessId '共通設定'
        $settings.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
        return
    }
    $hostWindow = Wait-Window $ProcessId '建物管理 mini'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (
        -not (Has-Name $hostWindow 'スマホ検針' ([System.Windows.Automation.ControlType]::Button)) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Has-Name $hostWindow 'スマホ検針' ([System.Windows.Automation.ControlType]::Button))) {
        throw '初回移行後に検針画面が表示されませんでした。'
    }
}

function Assert-MigratedState([string]$DataDirectory, [string]$ExpectedTimezone, [bool]$ExpectBackup) {
    $check = @'
import sqlite3
import sys
from pathlib import Path

root = Path(sys.argv[1])
timezone = sys.argv[2]
expect_backup = sys.argv[3] == "1"

def read(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)

with read(root / "meter_reading" / "meter_reading.db") as meter:
    if meter.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("検針 DB のスキーマ版が 9 ではありません。")
    series = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
with read(root / "common" / "common.db") as common:
    if common.execute("PRAGMA user_version").fetchone()[0] != 2:
        raise RuntimeError("共通 DB のスキーマ版が 2 ではありません。")
    staff = dict(common.execute("SELECT display_name, is_active FROM staff").fetchall())
    if staff != {"山田": 1, "佐藤": 0}:
        raise RuntimeError(f"移行後の担当者が不正です: {staff}")
    maps = common.execute(
        "SELECT source_application, source_database_id FROM staff_legacy_id_map"
    ).fetchall()
    if len(maps) != 2 or {row[0] for row in maps} != {"meter-reading"} or {row[1] for row in maps} != {series}:
        raise RuntimeError(f"担当者対応表が不正です: {maps}")
    actual_timezone = common.execute("SELECT timezone FROM common_settings").fetchone()[0]
    if actual_timezone != timezone:
        raise RuntimeError(f"タイムゾーンが不正です: {actual_timezone}")
backups = sorted((root / "backups").glob("initial-migration-*.db"))
if expect_backup:
    if len(backups) != 1:
        raise RuntimeError(f"自動保全 DB の数が不正です: {len(backups)}")
    with read(backups[0]) as backup:
        if backup.execute("PRAGMA user_version").fetchone()[0] != 6:
            raise RuntimeError("自動保全 DB が移行前の v6 ではありません。")
        if backup.execute("SELECT COUNT(*) FROM staff").fetchone()[0] != 2:
            raise RuntimeError("自動保全 DB の担当者が移行前と一致しません。")
elif backups:
    raise RuntimeError("旧保存先からの複製で自動保全 DB が作成されました。")
'@
    Invoke-ProjectPython @('-c', $check, $DataDirectory, $ExpectedTimezone, $(if ($ExpectBackup) { '1' } else { '0' }))
}

function Get-StaffIdentity([string]$DataDirectory) {
    $identity = @'
import sqlite3
import sys
from pathlib import Path

root = Path(sys.argv[1])
with sqlite3.connect((root / "common" / "common.db").as_uri() + "?mode=ro", uri=True) as common:
    rows = common.execute("SELECT staff_id, display_name FROM staff ORDER BY staff_id").fetchall()
    maps = common.execute("SELECT * FROM staff_legacy_id_map ORDER BY legacy_staff_id").fetchall()
with sqlite3.connect((root / "meter_reading" / "meter_reading.db").as_uri() + "?mode=ro", uri=True) as meter:
    series = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
print(repr((rows, maps, series)))
'@
    $output = & uv run --locked --no-sync python -c $identity $DataDirectory
    if ($LASTEXITCODE -ne 0) {
        throw '担当者の識別情報を取得できませんでした。'
    }
    return ($output -join "`n")
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$exePath = (Resolve-Path -LiteralPath $Executable).Path
if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) {
    throw '検証する exe が見つかりません。'
}
if ([IO.Path]::GetFileName($exePath) -cne 'building-manager-mini.exe') {
    throw "検証する exe の名前が building-manager-mini.exe ではありません: $exePath"
}
$localApplicationData = [Environment]::GetFolderPath('LocalApplicationData')
$installationGuardPath = Join-Path $localApplicationData 'building-manager-mini\installation.guard'
$legacyInstallationGuardPath = Join-Path $localApplicationData 'meter-reading-mini\installation.guard'
$legacyInstallationGuardExisted = Test-Path -LiteralPath $legacyInstallationGuardPath
$commonSchema = Join-Path (Split-Path -Parent $exePath) '_internal\building_manager_mini\db\schema.sql'
$sourceCommonSchema = Join-Path $projectRoot 'src\building_manager_mini\db\schema.sql'
$commonSchemaV1 = Join-Path (Split-Path -Parent $exePath) '_internal\building_manager_mini\db\schema_v1.sql'
$sourceCommonSchemaV1 = Join-Path $projectRoot 'src\building_manager_mini\db\schema_v1.sql'
$workLogSchema = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema.sql'
$sourceWorkLogSchema = Join-Path $projectRoot 'src\work_log_mini\db\schema.sql'
$workLogSchemaV1 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v1.sql'
$sourceWorkLogSchemaV1 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v1.sql'
$workLogSchemaV2 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v2.sql'
$sourceWorkLogSchemaV2 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v2.sql'
$workLogSchemaV3 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v3.sql'
$sourceWorkLogSchemaV3 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v3.sql'
$workLogSchemaV4 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v4.sql'
$sourceWorkLogSchemaV4 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v4.sql'
$workLogSchemaV5 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v5.sql'
$sourceWorkLogSchemaV5 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v5.sql'
$workLogSchemaV6 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v6.sql'
$sourceWorkLogSchemaV6 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v6.sql'
$workLogSchemaV7 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v7.sql'
$sourceWorkLogSchemaV7 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v7.sql'
$workLogSchemaV8 = Join-Path (Split-Path -Parent $exePath) '_internal\work_log_mini\db\schema_v8.sql'
$sourceWorkLogSchemaV8 = Join-Path $projectRoot 'src\work_log_mini\db\schema_v8.sql'
if (-not (Test-Path -LiteralPath $commonSchema -PathType Leaf)) {
    throw "共通 DB スキーマが exe に同梱されていません: $commonSchema"
}
if (-not (Test-Path -LiteralPath $commonSchemaV1 -PathType Leaf)) {
    throw "共通 DB v1 スキーマが exe に同梱されていません: $commonSchemaV1"
}
$bundledCommonSchemaHash = (Get-FileHash -LiteralPath $commonSchema -Algorithm SHA256).Hash
$sourceCommonSchemaHash = (Get-FileHash -LiteralPath $sourceCommonSchema -Algorithm SHA256).Hash
if ($bundledCommonSchemaHash -ne $sourceCommonSchemaHash) {
    throw "exe に同梱された共通 DB スキーマがソースと一致しません: $commonSchema"
}
$bundledCommonSchemaV1Hash = (Get-FileHash -LiteralPath $commonSchemaV1 -Algorithm SHA256).Hash
$sourceCommonSchemaV1Hash = (Get-FileHash -LiteralPath $sourceCommonSchemaV1 -Algorithm SHA256).Hash
if ($bundledCommonSchemaV1Hash -ne $sourceCommonSchemaV1Hash) {
    throw "exe に同梱された共通 DB v1 スキーマがソースと一致しません: $commonSchemaV1"
}
foreach ($schemaPath in @($workLogSchema, $workLogSchemaV1, $workLogSchemaV2, $workLogSchemaV3, $workLogSchemaV4, $workLogSchemaV5, $workLogSchemaV6, $workLogSchemaV7, $workLogSchemaV8)) {
    if (-not (Test-Path -LiteralPath $schemaPath -PathType Leaf)) {
        throw "業務日誌 DB スキーマが exe に同梱されていません: $schemaPath"
    }
}
$bundledWorkLogSchemaHash = (Get-FileHash -LiteralPath $workLogSchema -Algorithm SHA256).Hash
$sourceWorkLogSchemaHash = (Get-FileHash -LiteralPath $sourceWorkLogSchema -Algorithm SHA256).Hash
if ($bundledWorkLogSchemaHash -ne $sourceWorkLogSchemaHash) {
    throw "exe に同梱された業務日誌 DB スキーマがソースと一致しません: $workLogSchema"
}
$bundledWorkLogSchemaV1Hash = (Get-FileHash -LiteralPath $workLogSchemaV1 -Algorithm SHA256).Hash
$sourceWorkLogSchemaV1Hash = (Get-FileHash -LiteralPath $sourceWorkLogSchemaV1 -Algorithm SHA256).Hash
if ($bundledWorkLogSchemaV1Hash -ne $sourceWorkLogSchemaV1Hash) {
    throw "exe に同梱された業務日誌 DB v1 スキーマがソースと一致しません: $workLogSchemaV1"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV2 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV2 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v2 スキーマがソースと一致しません: $workLogSchemaV2"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV3 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV3 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v3 スキーマがソースと一致しません: $workLogSchemaV3"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV4 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV4 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v4 スキーマがソースと一致しません: $workLogSchemaV4"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV5 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV5 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v5 スキーマがソースと一致しません: $workLogSchemaV5"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV6 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV6 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v6 スキーマがソースと一致しません: $workLogSchemaV6"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV7 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV7 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v7 スキーマがソースと一致しません: $workLogSchemaV7"
}
if ((Get-FileHash -LiteralPath $workLogSchemaV8 -Algorithm SHA256).Hash -ne
    (Get-FileHash -LiteralPath $sourceWorkLogSchemaV8 -Algorithm SHA256).Hash) {
    throw "exe に同梱された業務日誌 DB v8 スキーマがソースと一致しません: $workLogSchemaV8"
}
Write-Output '共通 DB・業務日誌 DB スキーマの exe 同梱とソース一致を確認しました。'
$runDirectory = Join-Path ([IO.Path]::GetTempPath()) ("meter-exe-test-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $runDirectory | Out-Null
$dataDirectory = Join-Path $runDirectory 'data'
$shiftDataDirectory = Join-Path $runDirectory 'shift-only-data'
$commonV1Directory = Join-Path $runDirectory 'common-v1-data'
$legacyDataDirectory = Join-Path $runDirectory 'legacy-data'
$migrationDataDirectory = Join-Path $runDirectory 'migrated-data'
$emptyDataDirectory = Join-Path $runDirectory 'empty-data'
$commonOnlyDirectory = Join-Path $runDirectory 'common-only-data'
$threeDbDirectory = Join-Path $runDirectory 'three-db-data'
$workLogV1Directory = Join-Path $runDirectory 'work-log-v1-data'
$workLogV2Directory = Join-Path $runDirectory 'work-log-v2-data'
$workLogV6Directory = Join-Path $runDirectory 'work-log-v6-data'
$workLogV7Directory = Join-Path $runDirectory 'work-log-v7-data'
$workLogV8Directory = Join-Path $runDirectory 'work-log-v8-data'
$emptyTimezoneDirectory = Join-Path $runDirectory 'empty-zoneinfo'
$backupPath = Join-Path $runDirectory 'snapshot.zip'
$phase2Bundle = Join-Path $runDirectory 'phase2-bundle.zip'
$phase3Bundle = Join-Path $runDirectory 'phase3-bundle.zip'
$phase4Bundle = Join-Path $runDirectory 'phase4-bundle.zip'
$phase6Bundle = Join-Path $runDirectory 'phase6-bundle.zip'
$sheetPath = Join-Path $runDirectory 'sheet.html'
$chartPath = Join-Path $runDirectory 'chart.png'
$processes = [System.Collections.Generic.Dictionary[int, DateTime]]::new()
$unverifiedProcesses = [System.Collections.Generic.HashSet[int]]::new()
$environmentNames = @(
    'BUILDING_MANAGER_MINI_DATA_DIR',
    'METER_READING_MINI_DATA_DIR',
    'WEASYPRINT_DLL_DIRECTORIES',
    'PATH',
    'PYTHONTZPATH',
    'QT_QPA_PLATFORM',
    'PYTHONUTF8'
)
$previousEnvironment = @{}
$restorePending = $null
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

Push-Location $projectRoot
try {
    $env:PYTHONUTF8 = '1'
    $env:METER_READING_MINI_DATA_DIR = $null
    $diagnosticDataDirectory = Join-Path $runDirectory 'diagnostic-must-not-start-app'
    $diagnosticPdfPath = Join-Path $runDirectory 'pdf-runtime-diagnostic.pdf'
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $diagnosticDataDirectory
    $env:WEASYPRINT_DLL_DIRECTORIES = $null
    $env:PATH = (($previousEnvironment['PATH'] -split ';') | Where-Object {
        $_ -notmatch '(?i)(^|\\)msys64(\\|$)'
    }) -join ';'

    $monthlyDiagnosticPath = Join-Path $runDirectory 'pdf-runtime-monthly.pdf'
    foreach ($case in @(
        @{ Path = $diagnosticPdfPath; Monthly = $false },
        @{ Path = $monthlyDiagnosticPath; Monthly = $true }
    )) {
        $diagnosticArguments = @('--diagnose-pdf', "`"$($case.Path)`"")
        if ($case.Monthly) { $diagnosticArguments += '--monthly' }
        $diagnostic = Start-Process -FilePath $exePath -ArgumentList $diagnosticArguments `
            -WorkingDirectory $runDirectory -PassThru -Wait
        if ($diagnostic.ExitCode -ne 0) {
            $diagnosticErrorPath = "$($case.Path).error.txt"
            $diagnosticDetail = if (Test-Path -LiteralPath $diagnosticErrorPath -PathType Leaf) {
                Get-Content -LiteralPath $diagnosticErrorPath -Raw -Encoding utf8
            } else {
                '診断エラーの詳細ファイルがありません。'
            }
            throw "PDF 診断に失敗しました (終了コード $($diagnostic.ExitCode)): $diagnosticDetail"
        }
        if (-not (Test-Path -LiteralPath $case.Path -PathType Leaf)) {
            throw "PDF 診断が成功コードを返しましたが、PDF がありません: $($case.Path)"
        }
    }
    $failedDiagnosticPath = Join-Path $runDirectory 'pdf-output-is-directory.pdf'
    New-Item -ItemType Directory -Path $failedDiagnosticPath | Out-Null
    $failedDiagnostic = Start-Process -FilePath $exePath `
        -ArgumentList @('--diagnose-pdf', "`"$failedDiagnosticPath`"") `
        -WorkingDirectory $runDirectory -PassThru -Wait
    $failedDiagnosticError = "$failedDiagnosticPath.error.txt"
    if ($failedDiagnostic.ExitCode -ne 1 -or
        -not (Test-Path -LiteralPath $failedDiagnosticError -PathType Leaf)) {
        throw 'PDF 診断失敗時の終了コードまたは詳細ファイルを確認できませんでした。'
    }
    $failureDetail = Get-Content -LiteralPath $failedDiagnosticError -Raw -Encoding utf8
    if ($failureDetail -notmatch 'PDF 診断に失敗しました' -or
        $failureDetail -notmatch '(PermissionError|IsADirectoryError)') {
        throw "PDF 診断失敗の詳細が不正です: $failureDetail"
    }
    if (Test-Path -LiteralPath $diagnosticDataDirectory) {
        throw "PDF 診断が通常起動して保存先に触れました: $diagnosticDataDirectory"
    }
    $pangoDllDirectory = Join-Path (Split-Path -Parent $exePath) '_internal'
    $pangoDllNames = Get-Content -LiteralPath (Join-Path $projectRoot 'packaging\pango-dlls.txt') `
        -Encoding utf8 | Where-Object { $_ -and -not $_.StartsWith('#') }
    foreach ($dllName in $pangoDllNames) {
        $dllPath = Join-Path $pangoDllDirectory $dllName
        if (-not (Test-Path -LiteralPath $dllPath -PathType Leaf)) {
            throw "Pango 実行 DLL が exe に同梱されていません: $dllPath"
        }
    }
    $diagnosticPdfCheck = @'
import sys
from pypdf import PdfReader

reader = PdfReader(sys.argv[1])
expected_pages = int(sys.argv[2])
if len(reader.pages) != expected_pages:
    raise RuntimeError(f"診断 PDF のページ数が不正です: {len(reader.pages)}")

def has_embedded_font(reference):
    font = reference.get_object()
    descendants = font.get("/DescendantFonts")
    if descendants:
        font = descendants[0].get_object()
    descriptor = font.get("/FontDescriptor")
    if descriptor is None:
        return False
    descriptor = descriptor.get_object()
    return bool(descriptor.get("/FontFile") or descriptor.get("/FontFile2") or descriptor.get("/FontFile3"))

for page in reader.pages:
    width = float(page.mediabox.width)
    height = float(page.mediabox.height)
    if abs(width - 210 * 72 / 25.4) > 1 or not 0 < height <= 14400:
        raise RuntimeError(f"診断 PDF の寸法が不正です: {width} x {height} pt")
    fonts = page["/Resources"].get_object().get("/Font", {}).get_object()
    if not any(has_embedded_font(reference) for reference in fonts.values()):
        raise RuntimeError("診断 PDF にフォントが埋め込まれていません")
if expected_pages == 2 and "2 日目" not in reader.pages[1].extract_text():
    raise RuntimeError("月次診断 PDF の 2 日目がありません")
metadata = reader.metadata
if metadata.title != "業務日誌":
    raise RuntimeError(f"診断 PDF のタイトルが不正です: {metadata.title}")
for key in ("/Author", "/Subject", "/Keywords"):
    if metadata.get(key) is not None:
        raise RuntimeError(f"診断 PDF に不要なメタデータがあります: {key}")
'@
    Invoke-ProjectPython @('-c', $diagnosticPdfCheck, $diagnosticPdfPath, '1')
    Invoke-ProjectPython @('-c', $diagnosticPdfCheck, $monthlyDiagnosticPath, '2')
    Write-Output 'MSYS2 DLL なしでの日次・月次 PDF 診断と console=False での失敗詳細を確認しました。'

    [Environment]::SetEnvironmentVariable(
        'BUILDING_MANAGER_MINI_DATA_DIR', $previousEnvironment['BUILDING_MANAGER_MINI_DATA_DIR'], 'Process'
    )
    [Environment]::SetEnvironmentVariable(
        'WEASYPRINT_DLL_DIRECTORIES', $previousEnvironment['WEASYPRINT_DLL_DIRECTORIES'], 'Process'
    )
    [Environment]::SetEnvironmentVariable('PATH', $previousEnvironment['PATH'], 'Process')

    New-Item -ItemType Directory -Path $emptyTimezoneDirectory | Out-Null
    $env:PYTHONTZPATH = $emptyTimezoneDirectory
    [Environment]::SetEnvironmentVariable('QT_QPA_PLATFORM', $null, 'Process')

    $commonV1Database = Join-Path $commonV1Directory 'common\common.db'
    $prepareCommonV1 = @'
import sqlite3
import sys
from pathlib import Path
from building_manager_mini.db.migrations import _schema_ddl, _statements

path = Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(path, autocommit=True) as connection:
    for statement in _statements(_schema_ddl(1)):
        connection.execute(statement)
    connection.execute(
        "INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')"
    )
    connection.execute("PRAGMA user_version = 1")
'@
    Invoke-ProjectPython @('-c', $prepareCommonV1, $commonV1Database)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $commonV1Directory
    $commonV1 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $commonV1.Id
    $commonV1Id = Wait-LockProcess $commonV1Directory
    Register-Process $commonV1Id
    $selection = Wait-Window $commonV1Id '建物管理 mini'
    $settingsButton = Find-Name $selection '共通設定' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$selection.Current.NativeWindowHandle) $settingsButton
    $settings = Wait-Window $commonV1Id '共通設定'
    $commonV1MigrationCheck = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "common" / "common.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 2:
        raise RuntimeError("共通 DB v1 の移行後スキーマが v2 ではありません。")
    connection.execute("SELECT COUNT(*) FROM clients").fetchone()
archives = sorted((root / "backups").glob("automatic-*.zip"))
if len(archives) != 1:
    raise RuntimeError(f"共通 DB 移行前の自動保全 ZIP 数が不正です: {len(archives)}")
with ZipFile(archives[0]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    databases = {item["database_id"]: item for item in manifest["databases"]}
    if (
        sorted(archive.namelist()) != ["common.db", "manifest.json"]
        or databases["common"]["schema_version"] != 1
    ):
        raise RuntimeError("共通 DB v1 の自動保全 ZIP が移行前の版を保持していません。")
'@
    Invoke-ProjectPython @('-c', $commonV1MigrationCheck, $commonV1Directory)
    $clientTab = Find-Name $settings 'クライアント' ([System.Windows.Automation.ControlType]::TabItem)
    $clientTab.GetCurrentPattern(
        [System.Windows.Automation.SelectionItemPattern]::Pattern
    ).Select()
    $editCondition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit
    )
    $visibleEdits = @(
        $settings.FindAll([System.Windows.Automation.TreeScope]::Descendants, $editCondition) |
            Where-Object { -not $_.Current.IsOffscreen }
    )
    if ($visibleEdits.Count -lt 3) {
        throw "クライアント設定の入力欄が不足しています: $($visibleEdits.Count)"
    }
    $visibleEdits[1].GetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern
    ).SetValue('exe検証クライアント')
    $visibleEdits[2].GetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern
    ).SetValue('1')
    $saveClient = Find-Name $settings 'クライアントを保存' (
        [System.Windows.Automation.ControlType]::Button
    )
    Send-Click ([IntPtr]$settings.Current.NativeWindowHandle) $saveClient
    $clientCheck = @'
import sqlite3
import sys
from pathlib import Path

database = Path(sys.argv[1]) / "common" / "common.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    clients = connection.execute(
        "SELECT display_name, display_order, is_active FROM clients"
    ).fetchall()
if clients != [("exe検証クライアント", 1, 1)]:
    raise RuntimeError(f"exe 共通設定画面のクライアント保存が不正です: {clients}")
'@
    Invoke-ProjectPython @('-c', $clientCheck, $commonV1Directory)
    $settings.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    Close-Host $commonV1Id
    Write-Output '共通 DB v1 の exe 移行・移行前自動保全 ZIP・クライアント登録を確認しました。'

    $prepareWeatherStaff = @'
import sqlite3
import sys
from pathlib import Path

database = Path(sys.argv[1]) / "common" / "common.db"
with sqlite3.connect(database, autocommit=True) as connection:
    connection.execute(
        "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, ?, 1)",
        ("00000000-0000-4000-8000-000000000051", "exe検証担当"),
    )
'@
    Invoke-ProjectPython @('-c', $prepareWeatherStaff, $commonV1Directory)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $commonV1Directory
    $weatherApp = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $weatherApp.Id
    $weatherAppId = Wait-LockProcess $commonV1Directory
    Register-Process $weatherAppId
    $selection = Wait-Window $weatherAppId '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $workLogPage = Wait-Window $weatherAppId '建物管理 mini'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (
        -not (Has-Name $workLogPage '表示・作成' ([System.Windows.Automation.ControlType]::Button)) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Has-Name $workLogPage '表示・作成' ([System.Windows.Automation.ControlType]::Button))) {
        throw '業務日誌の画面が表示されませんでした。'
    }
    Assert-NoMailEntry $workLogPage '業務日誌画面'
    $settingsButton = Find-Name $workLogPage '業務日誌設定' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$workLogPage.Current.NativeWindowHandle) $settingsButton
    $workLogSettings = Wait-Window $weatherAppId '業務日誌の設定'
    $null = Find-Name $workLogSettings '観測地点の設定' ([System.Windows.Automation.ControlType]::Button)
    Assert-NoMailEntry $workLogSettings '業務日誌の設定'
    $workLogSettings.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while (
        [MeterSmokeNative]::FindWindow($weatherAppId, '業務日誌の設定', [IntPtr]::Zero) -ne [IntPtr]::Zero -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if ([MeterSmokeNative]::FindWindow($weatherAppId, '業務日誌の設定', [IntPtr]::Zero) -ne [IntPtr]::Zero) {
        throw '業務日誌の設定を閉じられませんでした。'
    }
    $staffCombo = Find-ComboNextToLabel $workLogPage '操作・保存担当者 (値・備考は提出対象)'
    Select-ComboItem $staffCombo 'exe検証担当' $weatherAppId
    $clientCombo = Find-ComboNextToLabel $workLogPage 'クライアント'
    Select-ComboItem $clientCombo 'exe検証クライアント' $weatherAppId
    $openJournal = Find-Name $workLogPage '表示・作成' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$workLogPage.Current.NativeWindowHandle) $openJournal
    $journalEditor = Wait-Window $weatherAppId '業務日誌編集'
    $null = Find-Name $journalEditor '保存' ([System.Windows.Automation.ControlType]::Button)
    Assert-NoMailEntry $journalEditor '業務日誌編集'
    $weatherTab = Find-Name $journalEditor '天気' ([System.Windows.Automation.ControlType]::TabItem)
    Send-Click ([IntPtr]$journalEditor.Current.NativeWindowHandle) $weatherTab
    $weatherEdit = Find-Name $journalEditor '天気概況 (昼)' ([System.Windows.Automation.ControlType]::Edit)
    $weatherEdit.GetCurrentPattern(
        [System.Windows.Automation.ValuePattern]::Pattern
    ).SetValue('晴')
        $precipitationTotal = Find-Name $journalEditor '降水量の合計 (mm)' (
            [System.Windows.Automation.ControlType]::Edit
        )
        $precipitationTotal.GetCurrentPattern(
            [System.Windows.Automation.ValuePattern]::Pattern
        ).SetValue('12.3')
        $precipitationMaximum = Find-Name $journalEditor '1 時間降水量の最大 (mm)' (
            [System.Windows.Automation.ControlType]::Edit
        )
        $precipitationMaximum.GetCurrentPattern(
            [System.Windows.Automation.ValuePattern]::Pattern
        ).SetValue('4.5')
        $averageTemperature = Find-Name $journalEditor '平均気温 (℃)' (
            [System.Windows.Automation.ControlType]::Edit
        )
        $averageTemperature.GetCurrentPattern(
            [System.Windows.Automation.ValuePattern]::Pattern
        ).SetValue('16.7')
    $saveJournal = Find-Name $journalEditor '保存' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$journalEditor.Current.NativeWindowHandle) $saveJournal
    $weatherManualCheck = @'
import json
import sqlite3
import sys
from pathlib import Path

database = Path(sys.argv[1]) / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    items = connection.execute(
        "SELECT item_id, source, value_json FROM journal_weather_items"
    ).fetchall()
    revision = connection.execute(
        "SELECT revision, reason FROM journal_revisions ORDER BY revision DESC LIMIT 1"
    ).fetchone()
    station_count = connection.execute("SELECT COUNT(*) FROM weather_stations").fetchone()[0]
    attempt_count = connection.execute(
        "SELECT COUNT(*) FROM journal_weather_fetch_attempts"
    ).fetchone()[0]
expected = {
    "weather_day": "晴",
    "precipitation_total": "12.3",
    "precipitation_max_1h": "4.5",
    "temperature_average": "16.7",
}
actual = {
    item_id: (source, json.loads(value_json)["value"])
    for item_id, source, value_json in items
}
if any(actual.get(item_id) != ("manual", value) for item_id, value in expected.items()):
    raise RuntimeError(f"exe の天気項目の手入力が保存されていません: {actual}")
if revision is None or revision[0] != 2 or revision[1] != "weather_updated":
    raise RuntimeError(f"天気の手入力による版上げが不正です: {revision}")
if station_count != 0 or attempt_count != 0:
    raise RuntimeError(
        f"地点未割当の手入力シナリオで取得が試行されています: {station_count}, {attempt_count}"
    )
'@
    Invoke-ProjectPython @('-c', $weatherManualCheck, $commonV1Directory)
    $journalEditor.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    Close-Host $weatherAppId
    Write-Output 'Windows exe の地点未割当・天気手入力・保存・weather_updated 版上げと、メール送付の入口がないことを確認しました。'

    $legacyDatabase = Join-Path $legacyDataDirectory 'meter_reading.db'
    New-Item -ItemType Directory -Path $legacyDataDirectory | Out-Null
    $prepareLegacy = @'
import sys
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import create_schema

schema = files("meter_reading_mini.db").joinpath("schema_v6.sql").read_text(encoding="utf-8")
with closing(connect(Path(sys.argv[1]))) as conn:
    create_schema(conn, schema, version=6)
    conn.execute("INSERT INTO staff (id, name, is_active) VALUES (1, '山田', 1), (2, '佐藤', 0)")
    conn.execute(
        "INSERT OR REPLACE INTO meter_app_settings (setting_key, setting_value, updated_at) "
        "VALUES ('app.timezone.v1', 'America/New_York', '2026-01-01 00:00:00')"
    )
'@
    Invoke-ProjectPython @('-c', $prepareLegacy, $legacyDatabase)
    $legacyDatabaseHash = (Get-FileHash -LiteralPath $legacyDatabase -Algorithm SHA256).Hash

    # 旧保存先からの複製経路: 確認 → 移行 → 完了通知を共通入口から実行し、検針選択時に 1 回だけ移行する。
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $migrationDataDirectory
    $env:METER_READING_MINI_DATA_DIR = $legacyDataDirectory
    $migration = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $migration.Id
    $migrationId = Wait-LockProcess $migrationDataDirectory
    Register-Process $migrationId
    Invoke-InitialMigration $migrationId $true
    $main = Wait-Window $migrationId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $migrationProcess = Get-Process -Id $migrationId -ErrorAction SilentlyContinue
    if ($null -ne $migrationProcess -and -not $migrationProcess.WaitForExit(30000)) {
        throw '移行後の exe が終了しませんでした。'
    }
    Assert-MigratedState $migrationDataDirectory 'America/New_York' $false
    if ((Get-FileHash -LiteralPath $legacyDatabase -Algorithm SHA256).Hash -ne $legacyDatabaseHash) {
        throw '旧保存先からの移行で旧 DB が変更されました。'
    }
    if (Get-ChildItem -LiteralPath $legacyDataDirectory -Filter 'meter_reading.db-*') {
        throw '旧保存先からの移行で旧保存先に副ファイルが残りました。'
    }
    $migrationIdentity = Get-StaffIdentity $migrationDataDirectory
    $migration = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $migration.Id
    $migrationId = Wait-LockProcess $migrationDataDirectory
    Register-Process $migrationId
    Check-Timezone $migrationId 'America/New_York'
    if ((Get-StaffIdentity $migrationDataDirectory) -ne $migrationIdentity) {
        throw '再起動で担当者 UUID・対応表・系統 UUID が変化しました。'
    }
    $main = Wait-Window $migrationId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $migrationProcess = Get-Process -Id $migrationId -ErrorAction SilentlyContinue
    if ($null -ne $migrationProcess -and -not $migrationProcess.WaitForExit(30000)) {
        throw '再起動した exe が終了しませんでした。'
    }
    Write-Output '旧保存先の v6 DB を確認後に移行し、旧 DB 不変・再起動で再移行しないことを確認しました。'
    $env:METER_READING_MINI_DATA_DIR = $null

    # 新ルート v6 経路: 共通設定の入口から移行し、移行前の検針 DB を自動保全する。
    $currentRootDirectory = Join-Path $runDirectory 'current-root-data'
    $currentRootDatabase = Join-Path $currentRootDirectory 'meter_reading\meter_reading.db'
    New-Item -ItemType Directory -Path (Split-Path -Parent $currentRootDatabase) -Force | Out-Null
    Invoke-ProjectPython @('-c', $prepareLegacy, $currentRootDatabase)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $currentRootDirectory
    $current = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $current.Id
    $currentId = Wait-LockProcess $currentRootDirectory
    Register-Process $currentId
    Invoke-InitialMigration $currentId $false -ThroughCommonSettings
    $main = Wait-Window $currentId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $currentProcess = Get-Process -Id $currentId -ErrorAction SilentlyContinue
    if ($null -ne $currentProcess -and -not $currentProcess.WaitForExit(30000)) {
        throw '新ルート v6 を移行した exe が終了しませんでした。'
    }
    Assert-MigratedState $currentRootDirectory 'America/New_York' $true
    $current = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $current.Id
    $currentId = Wait-LockProcess $currentRootDirectory
    Register-Process $currentId
    Check-Timezone $currentId 'America/New_York'
    $main = Wait-Window $currentId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $currentProcess = Get-Process -Id $currentId -ErrorAction SilentlyContinue
    if ($null -ne $currentProcess -and -not $currentProcess.WaitForExit(30000)) {
        throw '新ルート v6 を移行した exe の再起動後に終了しませんでした。'
    }
    Write-Output '新ルート v6 DB を共通設定の入口から移行し、自動保全 DB の作成を確認しました。'

    # 異常状態: 共通 DB のない v8 は DB を変更せず中止する。
    $abnormalDirectory = Join-Path $runDirectory 'abnormal-data'
    $abnormalDatabase = Join-Path $abnormalDirectory 'meter_reading\meter_reading.db'
    New-Item -ItemType Directory -Path (Split-Path -Parent $abnormalDatabase) -Force | Out-Null
    $createCurrentSchema = @'
import sys
from pathlib import Path
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db.migrations import open_database

path = Path(sys.argv[1])
open_database(path, path.parent, backup_timestamp=local_timestamp_for_filename).close()
'@
    Invoke-ProjectPython @('-c', $createCurrentSchema, $abnormalDatabase)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $abnormalDirectory
    $abnormal = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $abnormal.Id
    $abnormalId = Wait-LockProcess $abnormalDirectory
    Register-Process $abnormalId
    $selection = Wait-Window $abnormalId '建物管理 mini'
    Select-ApplicationTile $selection '検針'
    $notice = Wait-Window $abnormalId '入力内容を確認してください'
    Close-Notice $notice
    $selection.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $abnormalProcess = Get-Process -Id $abnormalId -ErrorAction SilentlyContinue
    if ($null -ne $abnormalProcess -and -not $abnormalProcess.WaitForExit(30000)) {
        throw '異常状態を検出した exe が終了しませんでした。'
    }
    if (Test-Path -LiteralPath (Join-Path $abnormalDirectory 'common\common.db')) {
        throw '共通 DB のない v8 の検出時に共通 DB が作成されました。'
    }
    Write-Output '共通 DB のない v8 の異常状態で中止し、共通 DB を作成しないことを確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $shiftDataDirectory
    $shift = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $shift.Id
    $shiftProcessId = Wait-LockProcess $shiftDataDirectory
    Register-Process $shiftProcessId
    $selection = Wait-Window $shiftProcessId '建物管理 mini'
    foreach ($applicationName in @('検針', '業務日誌', 'シフト管理')) {
        $null = Find-Name $selection $applicationName ([System.Windows.Automation.ControlType]::CheckBox)
    }
    $shiftDatabase = Join-Path $shiftDataDirectory 'shift\shift.db'
    if (Test-Path -LiteralPath $shiftDatabase) {
        throw 'シフト管理を選択する前にシフト DB が作成されました。'
    }
    Select-ApplicationTile $selection 'シフト管理'
    $shiftHost = Wait-Window $shiftProcessId '建物管理 mini'
    $shiftDeadline = [DateTime]::UtcNow.AddSeconds(15)
    while (
        -not (Has-Name $shiftHost '月間シフト' ([System.Windows.Automation.ControlType]::TabItem)) -and
        [DateTime]::UtcNow -lt $shiftDeadline
    ) {
        Start-Sleep -Milliseconds 100
    }
    if (-not (Has-Name $shiftHost '月間シフト' ([System.Windows.Automation.ControlType]::TabItem))) {
        throw 'シフト管理を選択しましたが、月間シフト画面が表示されませんでした。'
    }
    $databaseDeadline = [DateTime]::UtcNow.AddSeconds(15)
    while (
        -not (Test-Path -LiteralPath $shiftDatabase) -and
        [DateTime]::UtcNow -lt $databaseDeadline
    ) {
        Start-Sleep -Milliseconds 100
    }
    if (-not (Test-Path -LiteralPath $shiftDatabase -PathType Leaf)) {
        throw "シフト管理選択後にシフト DB が作成されませんでした: $shiftDatabase"
    }
    foreach ($unselectedDatabase in @(
        (Join-Path $shiftDataDirectory 'meter_reading\meter_reading.db'),
        (Join-Path $shiftDataDirectory 'work_log\work_log.db')
    )) {
        if (Test-Path -LiteralPath $unselectedDatabase) {
            throw "選択していないアプリの DB が作成されました: $unselectedDatabase"
        }
    }
    $shiftHost.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $shiftProcess = Get-Process -Id $shiftProcessId -ErrorAction SilentlyContinue
    if ($null -ne $shiftProcess -and -not $shiftProcess.WaitForExit(30000)) {
        throw 'シフト管理の初回起動後に exe を終了できませんでした。'
    }
    $shiftSchemaCheck = @'
import sqlite3
import sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as connection:
    actual = connection.execute("PRAGMA user_version").fetchone()[0]
    if actual != 7:
        raise RuntimeError(f"シフト DB のスキーマ版が不正: {actual}")
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'shift_settings'"
    ).fetchone() is None:
        raise RuntimeError("シフト DB の初期テーブルがありません")
'@
    Invoke-ProjectPython @('-c', $shiftSchemaCheck, $shiftDatabase)
    Write-Output '3 アプリの選択肢・選択後だけのシフト DB v7 作成を確認しました。'

    Invoke-ProjectPython @('scripts\create_manual_test_data.py', '--data-dir', $dataDirectory, '--days-back', '30', '--measured-percent', '100')
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $dataDirectory
    $initial = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $initial.Id
    $processId = Wait-LockProcess $dataDirectory
    Register-Process $processId
    Check-DatabasePath $processId (Join-Path $dataDirectory 'meter_reading\meter_reading.db')
    Check-Timezone $processId 'Asia/Tokyo'
    Write-Output '起動・DB 保存先・Asia/Tokyo の同梱データを確認しました。'

    if (-not (Test-Path -LiteralPath $installationGuardPath -PathType Leaf)) {
        throw "起動中の exe の更新・削除ガードがありません: $installationGuardPath"
    }
    if (Test-ExclusiveFileOpen $installationGuardPath) {
        throw "起動中の exe が更新・削除ガードを共有取得していません: $installationGuardPath"
    }
    if (Get-ChildItem -LiteralPath $dataDirectory -Recurse -Filter 'installation.guard' -Force) {
        throw '更新・削除ガードが DB 保存先に作成されました。'
    }
    if (-not $legacyInstallationGuardExisted -and (Test-Path -LiteralPath $legacyInstallationGuardPath)) {
        throw "旧検針アプリのガードが作成されました: $legacyInstallationGuardPath"
    }
    Write-Output "新しい更新・削除ガード ($installationGuardPath) の共有取得と保存先・旧ガードからの独立を確認しました。"

    $duplicate = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $duplicate.Id
    $notice = Wait-Window $duplicate.Id 'アプリケーションを起動できません'
    $null = Find-Name $notice 'アプリケーションは既に起動しています。' ([System.Windows.Automation.ControlType]::Text)
    Close-Notice $notice
    if (-not $duplicate.WaitForExit(30000) -or $duplicate.ExitCode -ne 2) {
        throw '二重起動の拒否を確認できませんでした。'
    }
    Write-Output '二重起動の拒否と GUI 通知を確認しました。'

    $main = Wait-Window $processId '建物管理 mini'
    $button = Find-Name $main '使用量集計' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$main.Current.NativeWindowHandle) $button
    $dashboard = Wait-Window $processId '使用量の集計'
    # 既定の開始日 (当月 1 日) では月初に過去の実測が期間外になるため、年の欄を 1 年前へ戻す。
    # QDateEdit は UI Automation の値設定に対応しないため、年の欄を選んで下矢印キーを送る。
    $startDate = Find-IdSuffix $dashboard 'aggregationStartDate'
    $dashboardHandle = [IntPtr]$dashboard.Current.NativeWindowHandle
    $startValue = $startDate.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $initialStart = $startValue.Current.Value
    Send-Click $dashboardHandle $startDate 6
    Start-Sleep -Milliseconds 200
    if (
        -not [MeterSmokeNative]::PostMessage($dashboardHandle, 0x0100, [UIntPtr]0x28, [IntPtr]1) -or
        -not [MeterSmokeNative]::PostMessage($dashboardHandle, 0x0101, [UIntPtr]0x28, [IntPtr]0xC0000001L)
    ) {
        throw '集計の開始日を変更できません。'
    }
    Start-Sleep -Milliseconds 300
    if ($startValue.Current.Value -eq $initialStart) {
        throw "集計の開始日を変更できませんでした: $initialStart"
    }
    $refresh = Find-Name $dashboard '集計を取得' ([System.Windows.Automation.ControlType]::Button)
    Send-Click $dashboardHandle $refresh
    Start-Sleep -Milliseconds 500
    $combo = Find-IdSuffix $dashboard 'aggregationTarget'
    $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
    Start-Sleep -Milliseconds 150
    $items = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    $target = $items | Where-Object {
        $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::ListItem -and
        $_.Current.Name -like '*受電電力量*'
    } | Select-Object -First 1
    if ($null -eq $target) {
        throw '集計対象の受電電力量が見つかりません。'
    }
    Send-PopupClick $target
    Start-Sleep -Milliseconds 500
    $table = Find-IdSuffix $dashboard 'aggregationPeriodTable'
    # Qt は表示中の行だけを UI Automation へ公開するため、PageDown で直近の期間がある末尾へ移動する。
    $firstCell = $table.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::DataItem
        )
    ) | Select-Object -First 1
    if ($null -eq $firstCell) {
        throw '集計期間表の行が見つかりません。'
    }
    Send-Click $dashboardHandle $firstCell
    Start-Sleep -Milliseconds 300
    for ($page = 0; $page -lt 200; $page++) {
        if (
            -not [MeterSmokeNative]::PostMessage($dashboardHandle, 0x0100, [UIntPtr]0x22, [IntPtr]1) -or
            -not [MeterSmokeNative]::PostMessage($dashboardHandle, 0x0101, [UIntPtr]0x22, [IntPtr]0xC0000001L)
        ) {
            throw '集計期間表を移動できません。'
        }
    }
    Start-Sleep -Milliseconds 800
    $null = Find-Name $table '1.25' ([System.Windows.Automation.ControlType]::DataItem)
    $png = Find-Name $dashboard 'グラフを PNG 出力' ([System.Windows.Automation.ControlType]::Button)
    if (-not $png.Current.IsEnabled) {
        throw '数値系列の Qt Charts グラフを作成できませんでした。'
    }
    $scrollbars = $dashboard.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ScrollBar
        )
    )
    $scrollbar = $scrollbars |
        Where-Object { $_.Current.BoundingRectangle.Height -gt $_.Current.BoundingRectangle.Width } |
        Sort-Object { $_.Current.BoundingRectangle.Height } -Descending |
        Select-Object -First 1
    if ($null -eq $scrollbar) {
        throw '集計画面の縦スクロールバーが見つかりません。'
    }
    $range = $scrollbar.GetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern)
    if ($range.Current.IsReadOnly) {
        throw '集計画面をスクロールできません。'
    }
    $range.SetValue($range.Current.Maximum)
    Start-Sleep -Milliseconds 200
    if (
        $png.Current.BoundingRectangle.Top -lt $dashboard.Current.BoundingRectangle.Top -or
        $png.Current.BoundingRectangle.Bottom -gt $dashboard.Current.BoundingRectangle.Bottom
    ) {
        throw 'PNG 出力ボタンが画面内に表示されていません。'
    }
    Send-Click ([IntPtr]$dashboard.Current.NativeWindowHandle) $png
    $save = Wait-Window $processId '表示中のグラフをPNG出力'
    Save-FileDialog $save $chartPath
    $notice = Wait-Window $processId 'PNG 出力'
    Close-Notice $notice
    $chartCheck = @'
import sys
from PySide6.QtGui import QImage

image = QImage(sys.argv[1])
if image.isNull() or image.width() < 100 or image.height() < 100:
    raise RuntimeError("グラフ画像の形式または大きさが不正です。")
colors = {
    image.pixelColor(x, y).rgba()
    for x in range(0, image.width(), 20)
    for y in range(0, image.height(), 20)
}
if len(colors) < 2:
    raise RuntimeError("グラフ画像に描画された内容を確認できません。")
'@
    Invoke-ProjectPython @('-c', $chartCheck, $chartPath)
    $dashboard.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    Write-Output '実測値の集計結果と Qt Charts の PNG 出力を確認しました。'

    $main = Wait-Window $processId '建物管理 mini'
    $button = Find-Name $main 'スマホ検針' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$main.Current.NativeWindowHandle) $button
    $mobile = Wait-Window $processId 'スマホ検針'
    $button = Find-Name $mobile 'HTML シートを出力' ([System.Windows.Automation.ControlType]::Button)
    Send-Click ([IntPtr]$mobile.Current.NativeWindowHandle) $button
    $save = Wait-Window $processId '検針シートをHTML出力'
    Save-FileDialog $save $sheetPath
    $notice = Wait-Window $processId '検針シートを保存しました'
    if (-not (Test-Path -LiteralPath $sheetPath -PathType Leaf)) {
        throw 'スマホシートが出力されませんでした。'
    }
    Close-Notice $notice
    $mobile.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $browserCheck = @'
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

errors = []
external = []
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 360, "height": 640})
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: external.append(request.url) if not request.url.startswith("file:") else None)
    page.goto(Path(sys.argv[1]).as_uri(), wait_until="load")
    page.locator('.tab[data-tab="all"]').click()
    if page.locator(".card").count() < 1 or errors or external:
        raise RuntimeError(f"シート検証に失敗: errors={errors}, external={external}")
    browser.close()
'@
    Invoke-ProjectPython @('-c', $browserCheck, $sheetPath)
    Write-Output 'exe が出力したシートを file: URL の Chromium で確認しました。'

    # ZIP は出力ダイアログの状態を引き継がない別の起動で検証する。
    Close-Host $processId
    $initial = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $initial.Id
    $processId = Wait-LockProcess $dataDirectory
    Register-Process $processId
    Open-MeterReading $processId
    $main = Wait-Window $processId '建物管理 mini'
    Open-FileAction $main 'バックアップ・復元'
    $backup = Wait-Window $processId 'バックアップ・復元'
    Save-Bundle $backup $backupPath

    $changeRestoreData = @'
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.settings_repository import transaction
from meter_reading_mini.db.connection import connect as connect_meter

root = Path(sys.argv[1])
with closing(open_database(root / "common" / "common.db")) as connection, transaction(connection):
    connection.execute(
        "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, ?, 1)",
        (str(uuid4()), "復元前変更"),
    )
with closing(connect_meter(root / "meter_reading" / "meter_reading.db")) as connection:
    connection.execute(
        "INSERT INTO meter_app_settings (setting_key, setting_value, updated_at) "
        "VALUES ('verify.restore.marker', '復元前変更', '2026-01-01 00:00:00')"
    )
'@
    $checkRestore = @'
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

path = Path(sys.argv[1])
kind, expected_markers, *ids = sys.argv[2:]
versions = {"common": 2, "meter-reading": 9, "work-log": 9}
live_paths = {
    "common": "common/common.db",
    "meter-reading": "meter_reading/meter_reading.db",
    "work-log": "work_log/work_log.db",
}
queries = {
    "common": "SELECT COUNT(*) FROM staff WHERE display_name = '復元前変更'",
    "meter-reading": "SELECT COUNT(*) FROM meter_app_settings WHERE setting_key = 'verify.restore.marker'",
    "work-log": "SELECT COUNT(*) FROM work_log_settings WHERE max_photo_count = 11",
}

def check_database(db_path, identifier):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        count = connection.execute(queries[identifier]).fetchone()[0]
    if version != versions[identifier] or count != int(expected_markers):
        raise RuntimeError(f"スキーマ版または復元前変更の件数が不正: {db_path}, {version=}, {count=}")

if kind == "live":
    if {key for key, name in live_paths.items() if (path / name).is_file()} != set(ids):
        raise RuntimeError(f"現行 DB の構成が不正です: {path}")
    if (path / "recovery" / "pending.json").exists():
        raise RuntimeError(f"復元後に進行中記録が残りました: {path}")
    for identifier in ids:
        check_database(path / live_paths[identifier], identifier)
else:
    with ZipFile(path) as archive, TemporaryDirectory(dir=path.parent) as directory:
        manifest = json.loads(archive.read("manifest.json"))
        expected_names = ["manifest.json", *(f"{identifier}.db" for identifier in ids)]
        if sorted(archive.namelist()) != sorted(expected_names):
            raise RuntimeError(f"ZIP の収録ファイルが不正です: {path}")
        if (
            manifest["format_version"] != 1
            or manifest["kind"] != kind
            or manifest["app_version"] != version("building-manager-mini")
            or sorted(item["database_id"] for item in manifest["databases"]) != sorted(ids)
        ):
            raise RuntimeError(f"ZIP の manifest が不正です: {path}")
        for item in manifest["databases"]:
            identifier = item["database_id"]
            name = f"{identifier}.db"
            payload = archive.read(name)
            if (
                item["archive_path"] != name
                or item["schema_version"] != versions[identifier]
                or item["size"] != len(payload)
                or item["sha256"] != hashlib.sha256(payload).hexdigest()
            ):
                raise RuntimeError(f"ZIP 内の DB が manifest と一致しません: {path}, {name}")
            db_path = Path(directory) / name
            db_path.write_bytes(payload)
            check_database(db_path, identifier)
'@
    Invoke-ProjectPython @('-c', $checkRestore, $backupPath, 'user', '0', 'common', 'meter-reading')
    Invoke-ProjectPython @('-c', $changeRestoreData, $dataDirectory)
    Invoke-ProjectPython @('-c', $checkRestore, $dataDirectory, 'live', '1', 'common', 'meter-reading')
    $expectedPreview = @('common: 置換', 'スキーマ: v2 → v2', 'meter-reading: 置換', 'スキーマ: v9 → v9')
    $restartedId = Restore-Bundle $backup $backupPath $dataDirectory $expectedPreview
    Invoke-ProjectPython @('-c', $checkRestore, $dataDirectory, 'live', '0', 'common', 'meter-reading')
    $preserved = @(Get-ChildItem -LiteralPath (Join-Path $dataDirectory 'backups') -Filter 'automatic-*.zip' -File)
    if ($preserved.Count -ne 1) {
        throw '復元前の自動保全 ZIP を特定できません。'
    }
    Invoke-ProjectPython @('-c', $checkRestore, $preserved[0].FullName, 'automatic', '1', 'common', 'meter-reading')
    Write-Output '2 DB を取得時点へ戻し、操作前の内容を自動保全 ZIP に確認しました。'

    $backup = Open-SelectionBackup $restartedId
    $restartedId = Restore-Bundle $backup $preserved[0].FullName $dataDirectory (@('種別: 自動保全') + $expectedPreview)
    Invoke-ProjectPython @('-c', $checkRestore, $dataDirectory, 'live', '1', 'common', 'meter-reading')
    Write-Output '両入口で ZIP 復元を行い、2 DB の巻き戻し、自動保全 ZIP の再復元、選択画面への再起動を確認しました。'

    $backup = Open-SelectionBackup $restartedId
    $corruptBundle = Join-Path $runDirectory 'corrupt.zip'
    Set-Content -LiteralPath $corruptBundle -Value 'not a ZIP'
    Assert-RestoreRejected $backup $corruptBundle '拡張子は ZIP ですが、ZIP ヘッダーがありません。'
    Assert-RestoreRejected $backup $abnormalDatabase '単体復元の対象外です。v7 以降は ZIP を使用してください。'
    Invoke-ProjectPython @('-c', $checkRestore, $dataDirectory, 'live', '1', 'common', 'meter-reading')
    $backup.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    Check-DatabasePath $restartedId (Join-Path $dataDirectory 'meter_reading\meter_reading.db')
    Close-Host $restartedId
    Write-Output '破損 ZIP と v7 単体 DB の拒否を確認しました。'

    $preparePhase2Bundle = @'
import hashlib
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
from building_manager_mini.core.backup_bundle import (
    BUNDLE_FORMAT,
    BundleDatabase,
    BundleManifest,
    serialize_manifest,
)
from building_manager_mini.db.migrations import _schema_ddl, _statements
from importlib.resources import files
from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import create_schema

root = Path(sys.argv[1])
common_path = root / "phase2-common.db"
meter_path = root / "phase2-meter.db"
common_path.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(common_path, autocommit=True) as connection:
    for statement in _statements(_schema_ddl(1)):
        connection.execute(statement)
    connection.execute(
        "INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')"
    )
    connection.execute("PRAGMA user_version = 1")
schema_v7 = files("meter_reading_mini.db").joinpath("schema_v7.sql").read_text(encoding="utf-8")
with closing(connect(meter_path)) as connection:
    create_schema(connection, schema_v7, version=7)

entries = []
for identifier, path, schema_version in (
    ("common", common_path, 1),
    ("meter-reading", meter_path, 7),
):
    payload = path.read_bytes()
    entries.append(
        BundleDatabase(
            database_id=identifier,
            archive_path=f"{identifier}.db",
            schema_version=schema_version,
            sha256=hashlib.sha256(payload).hexdigest(),
            size=len(payload),
        )
    )
manifest = BundleManifest(
    format=BUNDLE_FORMAT,
    format_version=1,
    kind="user",
    created_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    app_version=version("building-manager-mini"),
    databases=entries,
)
with ZipFile(sys.argv[2], "w", compression=ZIP_DEFLATED) as archive:
    archive.writestr("manifest.json", serialize_manifest(manifest))
    archive.write(common_path, "common.db")
    archive.write(meter_path, "meter-reading.db")
'@
    Invoke-ProjectPython @('-c', $preparePhase2Bundle, $runDirectory, $phase2Bundle)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $dataDirectory
    $phase2 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $phase2.Id
    $phase2Id = Wait-LockProcess $dataDirectory
    Register-Process $phase2Id
    $backup = Open-SelectionBackup $phase2Id
    $phase2Preview = @(
        'common: 置換',
        'スキーマ: v1 → v2',
        'meter-reading: 置換',
        'スキーマ: v7 → v9'
    )
    $phase2Id = Restore-Bundle $backup $phase2Bundle $dataDirectory $phase2Preview
    Invoke-ProjectPython @(
        '-c', $checkRestore, $dataDirectory, 'live', '0', 'common', 'meter-reading'
    )
    Close-Host $phase2Id
    Write-Output 'Phase 2 の 2 DB ZIP (共通 v1・検針 v7) を exe から復元し、v2・v9 への移行を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV1Directory
    $workLogV1Setup = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV1Setup.Id
    $workLogV1SetupId = Wait-LockProcess $workLogV1Directory
    Register-Process $workLogV1SetupId
    Open-MeterReading $workLogV1SetupId
    Close-Host $workLogV1SetupId
    $prepareWorkLogBundle = @'
import hashlib
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
from importlib.metadata import version
from work_log_mini.db.migrations import _schema_sql, _statements
from building_manager_mini.core.backup_bundle import (
    BUNDLE_FORMAT,
    BundleDatabase,
    BundleManifest,
    serialize_manifest,
)

root = Path(sys.argv[1])
schema_version = int(sys.argv[3])
work_log_path = root / "work_log" / "work_log.db"
work_log_path.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(work_log_path, autocommit=True) as connection:
    for statement in _statements(_schema_sql(schema_version)):
        connection.execute(statement)
    connection.execute(
        "INSERT INTO work_log_settings (singleton, max_photo_count) VALUES (1, ?)",
        (8 if schema_version == 2 else 10,),
    )
    if schema_version >= 3:
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
    connection.execute(f"PRAGMA user_version = {schema_version}")

paths = {
    "common": root / "common" / "common.db",
    "meter-reading": root / "meter_reading" / "meter_reading.db",
    "work-log": work_log_path,
}
entries = []
for identifier, path in paths.items():
    payload = path.read_bytes()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
    entries.append(
        BundleDatabase(
            database_id=identifier,
            archive_path=f"{identifier}.db",
            schema_version=schema_version,
            sha256=hashlib.sha256(payload).hexdigest(),
            size=len(payload),
        )
    )
manifest = BundleManifest(
    format=BUNDLE_FORMAT,
    format_version=1,
    kind="user",
    created_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    app_version=version("building-manager-mini"),
    databases=entries,
)
with ZipFile(sys.argv[2], "w", compression=ZIP_DEFLATED) as archive:
    archive.writestr("manifest.json", serialize_manifest(manifest))
    for identifier, path in paths.items():
        archive.write(path, f"{identifier}.db")
'@
    Invoke-ProjectPython @('-c', $prepareWorkLogBundle, $workLogV1Directory, $phase3Bundle, '1')
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV1Directory
    $workLogV1 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV1.Id
    $workLogV1Id = Wait-LockProcess $workLogV1Directory
    Register-Process $workLogV1Id
    $selection = Wait-Window $workLogV1Id '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $workLogV1Database = Join-Path $workLogV1Directory 'work_log\work_log.db'
    $workLogReadyMessage = 'クライアントが登録されていません。共通設定から登録してください。'
    while (
        (-not (Test-Path -LiteralPath $workLogV1Database -PathType Leaf) -or
         -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $workLogV1Database -PathType Leaf) -or
        -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) {
        throw '業務日誌 DB v1 の起動時移行と画面表示を確認できませんでした。'
    }
    $workLogV1MigrationCheck = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v1 の exe 起動時移行後スキーマが v9 ではありません。")
    if connection.execute(
        "SELECT singleton, available_time FROM weather_settings"
    ).fetchone() != (1, "06:00"):
        raise RuntimeError("業務日誌 DB v1 の移行後に天気設定がありません。")
    connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone()
archives = sorted((root / "backups").glob("automatic-*.zip"))
if len(archives) != 1:
    raise RuntimeError(f"業務日誌 DB v1 移行前の自動保全 ZIP 数が不正です: {len(archives)}")
with ZipFile(archives[0]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    databases = {item["database_id"]: item for item in manifest["databases"]}
    if (
        sorted(archive.namelist()) != ["common.db", "manifest.json", "meter-reading.db", "work-log.db"]
        or databases["work-log"]["schema_version"] != 1
    ):
        raise RuntimeError("業務日誌 DB v1 の自動保全 ZIP が移行前の版を保持していません。")
'@
    Invoke-ProjectPython @('-c', $workLogV1MigrationCheck, $workLogV1Directory)
    Close-Host $workLogV1Id
    $workLogV1Restore = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV1Restore.Id
    $workLogV1RestoreId = Wait-LockProcess $workLogV1Directory
    Register-Process $workLogV1RestoreId
    $backup = Open-SelectionBackup $workLogV1RestoreId
    $phase3Preview = @(
        'common: 置換', 'スキーマ: v2 → v2',
        'meter-reading: 置換', 'スキーマ: v9 → v9',
        'work-log: 置換', 'スキーマ: v1 → v9'
    )
    $workLogV1RestoreId = Restore-Bundle $backup $phase3Bundle $workLogV1Directory $phase3Preview
    Invoke-ProjectPython @(
        '-c', $checkRestore, $workLogV1Directory, 'live', '0', 'common', 'meter-reading', 'work-log'
    )
    Close-Host $workLogV1RestoreId
    Write-Output '業務日誌 DB v1 の exe 起動時移行・移行前自動保全 ZIP・Phase 3 の 3 DB ZIP 復元を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV2Directory
    $workLogV2Setup = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV2Setup.Id
    $workLogV2SetupId = Wait-LockProcess $workLogV2Directory
    Register-Process $workLogV2SetupId
    Open-MeterReading $workLogV2SetupId
    Close-Host $workLogV2SetupId
    Invoke-ProjectPython @('-c', $prepareWorkLogBundle, $workLogV2Directory, $phase4Bundle, '2')
    $workLogV2 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV2.Id
    $workLogV2Id = Wait-LockProcess $workLogV2Directory
    Register-Process $workLogV2Id
    Open-MeterReading $workLogV2Id
    $workLogV2MigrationCheck = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v2 の起動時移行後スキーマが v9 ではありません。")
    if connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (8,):
        raise RuntimeError("業務日誌 DB v2 の設定が保持されていません。")
    if connection.execute("SELECT singleton, available_time FROM weather_settings").fetchone() != (1, "06:00"):
        raise RuntimeError("業務日誌 DB v2 の移行後に天気設定がありません。")
archives = sorted((root / "backups").glob("automatic-*.zip"))
if len(archives) != 1:
    raise RuntimeError(f"業務日誌 DB v2 移行前の自動保全 ZIP 数が不正です: {len(archives)}")
with ZipFile(archives[0]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    databases = {item["database_id"]: item for item in manifest["databases"]}
    if databases["work-log"]["schema_version"] != 2:
        raise RuntimeError("業務日誌 DB v2 移行前の自動保全 ZIP が v2 ではありません。")
    with TemporaryDirectory(dir=root) as directory:
        previous_path = Path(directory) / "work-log.db"
        previous_path.write_bytes(archive.read("work-log.db"))
        with closing(sqlite3.connect(previous_path.as_uri() + "?mode=ro", uri=True)) as previous:
            if previous.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise RuntimeError("自動保全 ZIP 内の業務日誌 DB が v2 ではありません。")
            if previous.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (8,):
                raise RuntimeError("自動保全 ZIP に移行前の設定が保持されていません。")
'@
    Invoke-ProjectPython @('-c', $workLogV2MigrationCheck, $workLogV2Directory)
    Close-Host $workLogV2Id
    Write-Output '業務日誌 DB v2 の登録アプリ起動時移行・移行前自動保全 ZIP を確認しました。'

    $changeWorkLogV2 = @'
import sqlite3
import sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]) / "work_log" / "work_log.db", autocommit=True) as connection:
    connection.execute("UPDATE work_log_settings SET max_photo_count = 11 WHERE singleton = 1")
'@
    Invoke-ProjectPython @('-c', $changeWorkLogV2, $workLogV2Directory)
    $workLogV2 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV2.Id
    $workLogV2Id = Wait-LockProcess $workLogV2Directory
    Register-Process $workLogV2Id
    $backup = Open-SelectionBackup $workLogV2Id
    $phase4Preview = @(
        'common: 置換', 'スキーマ: v2 → v2',
        'meter-reading: 置換', 'スキーマ: v9 → v9',
        'work-log: 置換', 'スキーマ: v2 → v9'
    )
    $workLogV2Id = Restore-Bundle $backup $phase4Bundle $workLogV2Directory $phase4Preview
    Invoke-ProjectPython @(
        '-c', $checkRestore, $workLogV2Directory, 'live', '0', 'common', 'meter-reading', 'work-log'
    )
    $checkPhase4Restore = @'
import sqlite3
import sys
from pathlib import Path
database = Path(sys.argv[1]) / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (8,):
        raise RuntimeError("Phase 4 ZIP の設定が復元されていません。")
    if connection.execute("SELECT singleton, available_time FROM weather_settings").fetchone() != (1, "06:00"):
        raise RuntimeError("Phase 4 ZIP の復元後に天気設定がありません。")
'@
    Invoke-ProjectPython @('-c', $checkPhase4Restore, $workLogV2Directory)
    Close-Host $workLogV2Id
    Write-Output 'Phase 4 の 3 DB ZIP (業務日誌 v2) の exe 復元・v9 移行・設定の復元を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV6Directory
    $workLogV6Setup = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV6Setup.Id
    $workLogV6SetupId = Wait-LockProcess $workLogV6Directory
    Register-Process $workLogV6SetupId
    Open-MeterReading $workLogV6SetupId
    Close-Host $workLogV6SetupId
    Invoke-ProjectPython @('-c', $prepareWorkLogBundle, $workLogV6Directory, $phase6Bundle, '6')
    $workLogV6 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV6.Id
    $workLogV6Id = Wait-LockProcess $workLogV6Directory
    Register-Process $workLogV6Id
    Open-MeterReading $workLogV6Id
    $workLogV6MigrationCheck = @'
import json
import sqlite3
import sys
from pathlib import Path
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v6 の起動時移行後スキーマが v9 ではありません。")
    connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone()
archives = sorted((root / "backups").glob("automatic-*.zip"))
if len(archives) != 1:
    raise RuntimeError("業務日誌 DB v6 の移行前自動保全 ZIP 数が不正です。")
with ZipFile(archives[0]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    databases = {item["database_id"]: item for item in manifest["databases"]}
    if databases["work-log"]["schema_version"] != 6:
        raise RuntimeError("業務日誌 DB v6 の移行前自動保全 ZIP が v6 ではありません。")
'@
    Invoke-ProjectPython @('-c', $workLogV6MigrationCheck, $workLogV6Directory)
    Close-Host $workLogV6Id
    $workLogV6Restore = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV6Restore.Id
    $workLogV6RestoreId = Wait-LockProcess $workLogV6Directory
    Register-Process $workLogV6RestoreId
    $backup = Open-SelectionBackup $workLogV6RestoreId
    $phase6Preview = @(
        'common: 置換', 'スキーマ: v2 → v2',
        'meter-reading: 置換', 'スキーマ: v9 → v9',
        'work-log: 置換', 'スキーマ: v6 → v9'
    )
    $workLogV6RestoreId = Restore-Bundle $backup $phase6Bundle $workLogV6Directory $phase6Preview
    Invoke-ProjectPython @(
        '-c', $checkRestore, $workLogV6Directory, 'live', '0', 'common', 'meter-reading', 'work-log'
    )
    Close-Host $workLogV6RestoreId
    Write-Output '業務日誌 DB v6 の exe 起動時移行・移行前自動保全 ZIP・Phase 6 相当 ZIP 復元を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV7Directory
    $workLogV7Setup = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV7Setup.Id
    $workLogV7SetupId = Wait-LockProcess $workLogV7Directory
    Register-Process $workLogV7SetupId
    Open-MeterReading $workLogV7SetupId
    Close-Host $workLogV7SetupId
    $prepareWorkLogV7 = @'
import sqlite3
import sys
from pathlib import Path
from work_log_mini.db.migrations import _schema_sql, _statements

database = Path(sys.argv[1]) / "work_log" / "work_log.db"
database.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(database, autocommit=True) as connection:
    for statement in _statements(_schema_sql(7)):
        connection.execute(statement)
    connection.execute(
        "INSERT INTO work_log_settings (singleton, max_photo_count) VALUES (1, 12)"
    )
    connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
'@
    Invoke-ProjectPython @('-c', $prepareWorkLogV7, $workLogV7Directory)
    $workLogV7 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV7.Id
    $workLogV7Id = Wait-LockProcess $workLogV7Directory
    Register-Process $workLogV7Id
    $selection = Wait-Window $workLogV7Id '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $workLogV7Database = Join-Path $workLogV7Directory 'work_log\work_log.db'
    while (
        (-not (Test-Path -LiteralPath $workLogV7Database -PathType Leaf) -or
         -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $workLogV7Database -PathType Leaf) -or
        -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) {
        throw '業務日誌 DB v7 の起動時移行と画面表示を確認できませんでした。'
    }
    $workLogV7MigrationCheck = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v7 の exe 起動時移行後スキーマが v9 ではありません。")
    if connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (12,):
        raise RuntimeError("業務日誌 DB v7 移行後に既存設定が保持されていません。")
    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("業務日誌 DB v7 の移行後に外部キー不整合があります。")
archives = sorted((root / "backups").glob("automatic-*.zip"))
matching = []
for path in archives:
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        databases = {item["database_id"]: item for item in manifest["databases"]}
        if databases.get("work-log", {}).get("schema_version") == 7:
            matching.append(path)
if len(matching) != 1:
    raise RuntimeError(f"業務日誌 DB v7 移行前自動保全 ZIP 数が不正です: {len(matching)}")
with ZipFile(matching[0]) as archive:
    previous_path = root / "work-log-v7-backup-check.db"
    previous_path.write_bytes(archive.read("work-log.db"))
    with closing(sqlite3.connect(previous_path.as_uri() + "?mode=ro", uri=True)) as previous:
        if previous.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise RuntimeError("業務日誌 DB v7 の自動保全 ZIP が v7 ではありません。")
        if previous.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (12,):
            raise RuntimeError("業務日誌 DB v7 の自動保全 ZIP に設定が保持されていません。")
previous_path.unlink()
'@
    Invoke-ProjectPython @('-c', $workLogV7MigrationCheck, $workLogV7Directory)
    Close-Host $workLogV7Id
    Write-Output '業務日誌 DB v7 の exe 起動時 v9 移行と移行前自動保全 ZIP を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV8Directory
    $workLogV8Setup = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV8Setup.Id
    $workLogV8SetupId = Wait-LockProcess $workLogV8Directory
    Register-Process $workLogV8SetupId
    Open-MeterReading $workLogV8SetupId
    Close-Host $workLogV8SetupId
    $prepareWorkLogV8 = @'
import sqlite3
import sys
from pathlib import Path
from work_log_mini.db.migrations import _schema_sql, _statements

database = Path(sys.argv[1]) / "work_log" / "work_log.db"
database.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(database, autocommit=True) as connection:
    for statement in _statements(_schema_sql(8)):
        connection.execute(statement)
    connection.execute(
        "INSERT INTO work_log_settings (singleton, max_photo_count) VALUES (1, 14)"
    )
    connection.execute(
        "INSERT INTO weather_settings (singleton, available_time) VALUES (1, '06:00')"
    )
'@
    Invoke-ProjectPython @('-c', $prepareWorkLogV8, $workLogV8Directory)
    $workLogV8 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV8.Id
    $workLogV8Id = Wait-LockProcess $workLogV8Directory
    Register-Process $workLogV8Id
    $selection = Wait-Window $workLogV8Id '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $workLogV8Database = Join-Path $workLogV8Directory 'work_log\work_log.db'
    while (
        (-not (Test-Path -LiteralPath $workLogV8Database -PathType Leaf) -or
         -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $workLogV8Database -PathType Leaf) -or
        -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) {
        throw '業務日誌 DB v8 の起動時移行と画面表示を確認できませんでした。'
    }
    $workLogV8MigrationCheck = @'
import json
import sqlite3
import sys
from pathlib import Path
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v8 の exe 起動時移行後スキーマが v9 ではありません。")
    if connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (14,):
        raise RuntimeError("業務日誌 DB v8 移行後に既存設定が保持されていません。")
    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("業務日誌 DB v8 の移行後に外部キー不整合があります。")
archives = sorted((root / "backups").glob("automatic-*.zip"))
if len(archives) != 1:
    raise RuntimeError("業務日誌 DB v8 移行前の自動保全 ZIP 数が不正です。")
with ZipFile(archives[0]) as archive:
    manifest = json.loads(archive.read("manifest.json"))
    databases = {item["database_id"]: item for item in manifest["databases"]}
    if databases["work-log"]["schema_version"] != 8:
        raise RuntimeError("業務日誌 DB v8 移行前の自動保全 ZIP が v8 ではありません。")
'@
    Invoke-ProjectPython @('-c', $workLogV8MigrationCheck, $workLogV8Directory)
    Close-Host $workLogV8Id
    Write-Output '業務日誌 DB v8 の exe 起動時 v9 移行・移行前自動保全 ZIP を確認しました。'

    $prepareWorkLogV4 = @'
import sqlite3
import sys
from pathlib import Path
from work_log_mini.db.migrations import _schema_sql, _statements

database = Path(sys.argv[1]) / "work_log" / "work_log.db"
database.unlink(missing_ok=True)
database.with_name(database.name + "-wal").unlink(missing_ok=True)
database.with_name(database.name + "-shm").unlink(missing_ok=True)
with sqlite3.connect(database, autocommit=True) as connection:
    for statement in _statements(_schema_sql(4)):
        connection.execute(statement)
    connection.execute("INSERT INTO work_log_settings (singleton, max_photo_count) VALUES (1, 13)")
    connection.execute("INSERT INTO weather_settings (singleton, available_time) VALUES (1, '06:00')")
    connection.execute(
        "INSERT INTO weather_stations (station_id, station_kind, prec_no, block_no, "
        "jma_station_name, display_name, observes_weather_day, observes_weather_night, "
        "observes_temperature_max, observes_temperature_min, observes_humidity_average, "
        "observes_humidity_minimum, confirmed_at, is_active, created_at) "
        "VALUES (?, 's1', '61', '47772', '京都', '検証地点', 1, 1, 1, 1, 1, 1, ?, 1, ?)",
        ("00000000-0000-4000-8000-000000000057", "2026-04-02 00:00:00", "2026-04-02 00:00:00"),
    )
    connection.execute("PRAGMA user_version = 4")
'@
    Invoke-ProjectPython @('-c', $prepareWorkLogV4, $workLogV1Directory)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $workLogV1Directory
    $workLogV4 = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $workLogV4.Id
    $workLogV4Id = Wait-LockProcess $workLogV1Directory
    Register-Process $workLogV4Id
    $selection = Wait-Window $workLogV4Id '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $workLogV4Database = Join-Path $workLogV1Directory 'work_log\work_log.db'
    while (
        (-not (Test-Path -LiteralPath $workLogV4Database -PathType Leaf) -or
         -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $workLogV4Database -PathType Leaf) -or
        -not (Has-Name $selection $workLogReadyMessage ([System.Windows.Automation.ControlType]::Text))) {
        throw '業務日誌 DB v4 の起動時移行と画面表示を確認できませんでした。'
    }
    $workLogV4MigrationCheck = @'
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

root = Path(sys.argv[1])
database = root / "work_log" / "work_log.db"
with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise RuntimeError("業務日誌 DB v4 の exe 起動時移行後スキーマが v9 ではありません。")
    if connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() != (13,):
        raise RuntimeError("業務日誌 DB v4 移行後に既存設定が保持されていません。")
    if connection.execute(
        "SELECT observes_precipitation_total, observes_precipitation_max_1h, "
        "observes_temperature_average FROM weather_stations"
    ).fetchone() != (0, 0, 0):
        raise RuntimeError("業務日誌 DB v4 移行後の新項目フラグが不正です。")
archives = sorted((root / "backups").glob("automatic-*.zip"))
matching = []
for path in archives:
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        databases = {item["database_id"]: item for item in manifest["databases"]}
        if databases.get("work-log", {}).get("schema_version") == 4:
            matching.append(path)
if len(matching) != 1:
    raise RuntimeError(f"業務日誌 DB v4 移行前の自動保全 ZIP 数が不正です: {len(matching)}")
with ZipFile(matching[0]) as archive, TemporaryDirectory(dir=root) as directory:
    previous_path = Path(directory) / "work-log.db"
    previous_path.write_bytes(archive.read("work-log.db"))
    with closing(sqlite3.connect(previous_path.as_uri() + "?mode=ro", uri=True)) as previous:
        if previous.execute("PRAGMA user_version").fetchone()[0] != 4:
            raise RuntimeError("移行前の自動保全 ZIP 内の業務日誌 DB が v4 ではありません。")
        if previous.execute(
            "SELECT max_photo_count FROM work_log_settings"
        ).fetchone() != (13,):
            raise RuntimeError("移行前の自動保全 ZIP に既存設定が保持されていません。")
'@
    Invoke-ProjectPython @('-c', $workLogV4MigrationCheck, $workLogV1Directory)
    Close-Host $workLogV4Id
    Write-Output '既存の業務日誌 DB v4 の exe 起動時 v9 移行・新項目の初期値を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $threeDbDirectory
    Write-Output '3 DB 検証用の新規保存先を初期化します。'
    $threeDb = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $threeDb.Id
    $threeDbId = Wait-LockProcess $threeDbDirectory
    Register-Process $threeDbId
    Open-MeterReading $threeDbId
    Close-Host $threeDbId

    Write-Output '新規保存先を再起動して業務日誌 DB を確認します。'
    $threeDb = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $threeDb.Id
    $threeDbId = Wait-LockProcess $threeDbDirectory
    Register-Process $threeDbId
    $selection = Wait-Window $threeDbId '建物管理 mini'
    Select-ApplicationTile $selection '業務日誌'
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $workLogDatabase = Join-Path $threeDbDirectory 'work_log\work_log.db'
    while (
        (-not (Test-Path -LiteralPath $workLogDatabase -PathType Leaf) -or
         -not (Has-Name $selection 'クライアントが登録されていません。共通設定から登録してください。' ([System.Windows.Automation.ControlType]::Text))) -and
        [DateTime]::UtcNow -lt $deadline
    ) {
        Start-Sleep -Milliseconds 200
    }
    if (-not (Test-Path -LiteralPath $workLogDatabase -PathType Leaf) -or
        -not (Has-Name $selection 'クライアントが登録されていません。共通設定から登録してください。' ([System.Windows.Automation.ControlType]::Text))) {
        throw '業務日誌画面または業務日誌 DB を確認できませんでした。'
    }
    Close-Host $threeDbId

    $threeDb = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $threeDb.Id
    $threeDbId = Wait-LockProcess $threeDbDirectory
    Register-Process $threeDbId
    $backup = Open-SelectionBackup $threeDbId
    $threeDbBackup = Join-Path $runDirectory 'three-db.zip'
    Save-Bundle $backup $threeDbBackup
    Invoke-ProjectPython @('-c', $checkRestore, $threeDbBackup, 'user', '0', 'common', 'meter-reading', 'work-log')
    Invoke-ProjectPython @('-c', $changeRestoreData, $threeDbDirectory)
    $changeWorkLog = @'
import sqlite3
import sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]) / "work_log" / "work_log.db", autocommit=True) as connection:
    connection.execute("UPDATE work_log_settings SET max_photo_count = 11 WHERE singleton = 1")
'@
    Invoke-ProjectPython @('-c', $changeWorkLog, $threeDbDirectory)
    Invoke-ProjectPython @('-c', $checkRestore, $threeDbDirectory, 'live', '1', 'common', 'meter-reading', 'work-log')
    $threeDbPreview = @(
        'common: 置換', 'スキーマ: v2 → v2',
        'meter-reading: 置換', 'スキーマ: v9 → v9',
        'work-log: 置換', 'スキーマ: v9 → v9'
    )
    $threeDbId = Restore-Bundle $backup $threeDbBackup $threeDbDirectory $threeDbPreview
    Invoke-ProjectPython @('-c', $checkRestore, $threeDbDirectory, 'live', '0', 'common', 'meter-reading', 'work-log')
    $threeDbPreserved = @(Get-ChildItem -LiteralPath (Join-Path $threeDbDirectory 'backups') -Filter 'automatic-*.zip' -File)
    if ($threeDbPreserved.Count -ne 1) {
        throw '3 DB 復元前の自動保全 ZIP を特定できません。'
    }
    Invoke-ProjectPython @('-c', $checkRestore, $threeDbPreserved[0].FullName, 'automatic', '1', 'common', 'meter-reading', 'work-log')
    $backup = Open-SelectionBackup $threeDbId
    $threeDbId = Restore-Bundle $backup $threeDbPreserved[0].FullName $threeDbDirectory (@('種別: 自動保全') + $threeDbPreview)
    Invoke-ProjectPython @('-c', $checkRestore, $threeDbDirectory, 'live', '1', 'common', 'meter-reading', 'work-log')
    Close-Host $threeDbId
    Write-Output '業務日誌 DB の作成と 3 DB ZIP・自動保全 ZIP の作成・復元を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $commonOnlyDirectory
    $commonOnly = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $commonOnly.Id
    $commonOnlyId = Wait-LockProcess $commonOnlyDirectory
    Register-Process $commonOnlyId
    $backup = Open-SelectionBackup $commonOnlyId
    $commonOnlyBackup = Join-Path $runDirectory 'common-only.zip'
    Save-Bundle $backup $commonOnlyBackup
    Invoke-ProjectPython @('-c', $checkRestore, $commonOnlyBackup, 'user', '0', 'common')
    $restartedId = Restore-Bundle $backup $commonOnlyBackup $commonOnlyDirectory @('common: 置換')
    Invoke-ProjectPython @('-c', $checkRestore, $commonOnlyDirectory, 'live', '0', 'common')
    Close-Host $restartedId
    Write-Output '共通 DB のみの新規環境で、ZIP の作成・復元後も検針 DB が作成されないことを確認しました。'

    $sourceModifiedAt = (Get-Item -LiteralPath $legacyDatabase).LastWriteTimeUtc
    $commonOnly = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $commonOnly.Id
    $commonOnlyId = Wait-LockProcess $commonOnlyDirectory
    Register-Process $commonOnlyId
    $backup = Open-SelectionBackup $commonOnlyId
    $restartedId = Restore-LegacyDatabase $backup $legacyDatabase $commonOnlyDirectory
    Invoke-ProjectPython @('-c', $checkRestore, $commonOnlyDirectory, 'live', '0', 'common', 'meter-reading')
    Assert-MigratedState $commonOnlyDirectory 'America/New_York' $false
    $automatic = @(Get-ChildItem -LiteralPath (Join-Path $commonOnlyDirectory 'backups') -Filter 'automatic-*.zip' -File)
    if ($automatic.Count -ne 2) {
        throw '共通 DB の ZIP 復元と旧単体復元の自動保全 ZIP がそろっていません。'
    }
    foreach ($bundle in $automatic) {
        Invoke-ProjectPython @('-c', $checkRestore, $bundle.FullName, 'automatic', '0', 'common')
    }
    if (
        (Get-FileHash -LiteralPath $legacyDatabase -Algorithm SHA256).Hash -ne $legacyDatabaseHash -or
        (Get-Item -LiteralPath $legacyDatabase).LastWriteTimeUtc -ne $sourceModifiedAt
    ) {
        throw '旧単体復元の原本 DB が変更されました。'
    }
    Close-Host $restartedId
    Write-Output '旧 v6 単体を別系統で復元し、担当者の新規追加・タイムゾーン・原本不変を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $abnormalDirectory
    $abnormal = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $abnormal.Id
    $abnormalId = Wait-LockProcess $abnormalDirectory
    Register-Process $abnormalId
    $backup = Open-SelectionBackup $abnormalId
    $button = Find-Name $backup 'ZIP バックアップを保存' ([System.Windows.Automation.ControlType]::Button)
    if ($button.Current.IsEnabled) {
        throw '共通 DB が欠損した状態で ZIP 作成が有効です。'
    }
    Assert-RestoreRejected $backup $commonOnlyBackup 'DB 異常時は必須 DB をすべて含むバックアップ ZIP のみ復元できます。'
    $restartedId = Restore-Bundle $backup $threeDbBackup $abnormalDirectory $threeDbPreview -WithoutAutomaticBackup
    Invoke-ProjectPython @('-c', $checkRestore, $abnormalDirectory, 'live', '0', 'common', 'meter-reading', 'work-log')
    $abnormalBackups = Join-Path $abnormalDirectory 'backups'
    $safety = @(Get-ChildItem -LiteralPath (Join-Path $abnormalBackups 'safety') -Directory)
    if (
        (Get-ChildItem -LiteralPath $abnormalBackups -Filter 'automatic-*.zip' -File) -or
        $safety.Count -ne 1 -or
        -not (Test-Path -LiteralPath (Join-Path $safety[0].FullName 'meter-reading.db') -PathType Leaf)
    ) {
        throw '共通 DB 欠損時の安全保全が期待値と一致しません。'
    }
    Close-Host $restartedId
    Write-Output '共通 DB 欠損時は ZIP 作成と不完全な ZIP の復元を拒否し、3 DB 復元後は安全保全先を通知することを確認しました。'

    $otherData = Join-Path $runDirectory 'new-york'
    $prepareTimezone = @'
import sys
from pathlib import Path
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db.migrations import open_database

data = Path(sys.argv[1])
paths = AppPaths.from_root(data)
ensure_dirs(paths)
paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
common = open_common_database(paths.common_db_path)
try:
    settings = SQLiteSettingsRepository(common)
    with transaction(common):
        settings.set_timezone("America/New_York")
finally:
    common.close()
connection = open_database(paths.db_path, paths.backup_dir, backup_timestamp=local_timestamp_for_filename)
connection.close()
'@
    Invoke-ProjectPython @('-c', $prepareTimezone, $otherData)
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $otherData
    $other = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $other.Id
    $otherId = Wait-LockProcess $otherData
    Register-Process $otherId
    Check-Timezone $otherId 'America/New_York'
    $main = Wait-Window $otherId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    Write-Output 'OS 標準のタイムゾーン検索先を除外して America/New_York を確認しました。'

    $env:BUILDING_MANAGER_MINI_DATA_DIR = $emptyDataDirectory
    $empty = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $empty.Id
    $emptyId = Wait-LockProcess $emptyDataDirectory
    Register-Process $emptyId
    Check-DatabasePath $emptyId (Join-Path $emptyDataDirectory 'meter_reading\meter_reading.db')
    $main = Wait-Window $emptyId '建物管理 mini'
    $main.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    $emptyProcess = Get-Process -Id $emptyId -ErrorAction SilentlyContinue
    if ($null -ne $emptyProcess -and -not $emptyProcess.WaitForExit(30000)) {
        throw '空の保存先から起動した exe が終了しませんでした。'
    }
    $schemaCheck = @'
import sqlite3
import sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as connection:
    actual = connection.execute("PRAGMA user_version").fetchone()[0]
    if actual != 9:
        raise RuntimeError(f"空の保存先から作成した DB のスキーマ版が不正: {actual}")
with sqlite3.connect(Path(sys.argv[2]).as_uri() + "?mode=ro", uri=True) as connection:
    actual = connection.execute("PRAGMA user_version").fetchone()[0]
    if actual != 2:
        raise RuntimeError(f"共通 DB のスキーマ版が不正: {actual}")
'@
    Invoke-ProjectPython @(
        '-c',
        $schemaCheck,
        (Join-Path $emptyDataDirectory 'meter_reading\meter_reading.db'),
        (Join-Path $emptyDataDirectory 'common\common.db')
    )
    Write-Output '空の保存先で exe が検針 DB v9 と共通 DB v2 を作成したことを確認しました。'

    $invalidDataPath = Join-Path $runDirectory 'not-a-directory'
    Set-Content -LiteralPath $invalidDataPath -Value 'invalid' -NoNewline
    if (-not (Test-Path -LiteralPath $invalidDataPath -PathType Leaf)) {
        throw '不正な保存先の検証用ファイルを作成できませんでした。'
    }
    $env:BUILDING_MANAGER_MINI_DATA_DIR = $invalidDataPath
    $failed = Start-Process -FilePath $exePath -WorkingDirectory $runDirectory -PassThru
    Register-Process $failed.Id
    $notice = Wait-Window $failed.Id 'アプリケーションを起動できません'
    $failureMessage = 'アプリケーションの起動に失敗しました。保存先と実行環境を確認してください。'
    $null = Find-Name $notice $failureMessage ([System.Windows.Automation.ControlType]::Text)
    Close-Notice $notice
    if (-not $failed.WaitForExit(30000) -or $failed.ExitCode -ne 1) {
        throw '不正な保存先での起動失敗を確認できませんでした。'
    }
    Write-Output 'コンソールなしでの早期起動エラー通知を確認しました。'
}
catch {
    Write-Output "検証エラー: $($_.Exception.Message)"
    foreach ($processIdToInspect in $processes.Keys) {
        $process = Get-Process -Id $processIdToInspect -ErrorAction SilentlyContinue
        if ($null -ne $process -and $process.Path -eq $exePath -and $process.MainWindowTitle) {
            Write-Output "検証中プロセスの画面: $($process.MainWindowTitle)"
        }
    }
    foreach ($directory in @(
        $dataDirectory,
        $shiftDataDirectory,
        $commonOnlyDirectory,
        $threeDbDirectory,
        $migrationDataDirectory,
        (Join-Path $runDirectory 'current-root-data'),
        (Join-Path $runDirectory 'abnormal-data'),
        (Join-Path $runDirectory 'new-york'),
        $emptyDataDirectory,
        $workLogV8Directory
    )) {
        $log = Join-Path $directory 'logs\app.log'
        if (Test-Path -LiteralPath $log -PathType Leaf) {
            Write-Output "一時データのアプリログ: $log"
            Get-Content -LiteralPath $log -Encoding utf8 -Tail 30
        }
    }
    throw
}
finally {
    $cleanupBlocked = $false
    if ($restorePending) {
        try {
            $restartedId = Wait-LockProcess $restorePending.DataDirectory $restorePending.PreviousId
            Register-Process $restartedId
        }
        catch [System.Management.Automation.RuntimeException] {
            Write-Output "再起動先を確認できませんでした: $($_.Exception.Message)"
            $cleanupBlocked = $true
        }
    }
    foreach ($entry in $processes.GetEnumerator()) {
        $process = Get-Process -Id $entry.Key -ErrorAction SilentlyContinue
        if (
            $null -ne $process -and
            $process.Path -eq $exePath -and
            $process.StartTime.ToUniversalTime() -eq $entry.Value
        ) {
            try {
                Stop-Process -Id $entry.Key -ErrorAction Stop
            }
            catch [Microsoft.PowerShell.Commands.ProcessCommandException] {
                if (-not $process.HasExited) {
                    throw
                }
            }
            if (-not $process.WaitForExit(10000)) {
                throw "検証用プロセス $($entry.Key) を終了できませんでした。"
            }
        }
    }
    $unverifiedRunning = @(
        foreach ($id in $unverifiedProcesses) {
            if (Get-Process -Id $id -ErrorAction SilentlyContinue) { $id }
        }
    )
    foreach ($name in $environmentNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], 'Process')
    }
    Pop-Location
    if ($cleanupBlocked -or $unverifiedRunning.Count -gt 0) {
        throw "未確認のプロセスがあるため一時データを保持しました: $runDirectory"
    }
    Remove-Item -LiteralPath $runDirectory -Recurse -Force
}
