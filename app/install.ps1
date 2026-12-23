# Adds Color Assistant to the Start menu, from where it can be pinned to the taskbar.
#
#   powershell -ExecutionPolicy Bypass -File app\install.ps1            add, or repair after a move
#   powershell -ExecutionPolicy Bypass -File app\install.ps1 -Remove    take it away
#
# The app keeps running from this folder : an update needs no new install. No admin rights.
param([switch]$Remove)
$ErrorActionPreference = 'Stop'

$appId = 'IsmaelOB.ColorAssistant'      # the same as in app.py : ties the window to the pinned icon
$link = Join-Path ([Environment]::GetFolderPath('Programs')) 'Color Assistant.lnk'

if ($Remove) {
    if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link }
    'Removed from the Start menu.'
    return
}

$main = Join-Path $PSScriptRoot 'app.py'
$icon = Join-Path $PSScriptRoot 'branding\color-assistant-icon.ico'
foreach ($f in $main, $icon) { if (-not (Test-Path -LiteralPath $f)) { throw "Missing : $f" } }

# the real folder of Python, not the shim on the PATH, and only one that can open the window
$python = & python -c "import sys, PySide6; print(sys.executable)"
if ($LASTEXITCODE -ne 0 -or -not $python) { throw 'Python with PySide6 was not found.' }
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "Missing : $pythonw" }

$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = $pythonw
$s.Arguments = '"' + $main + '"'
$s.WorkingDirectory = $PSScriptRoot
$s.IconLocation = "$icon,0"
$s.Description = 'Color Assistant'
$s.Save()

# WScript.Shell cannot write the app id, and without it a pinned icon and its window stay apart
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class AppIdOfLink {
    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct Key { public Guid Format; public uint Id; }

    [StructLayout(LayoutKind.Sequential)]
    struct Value { public ushort Type; public ushort A, B, C; public IntPtr Text; public IntPtr More; }

    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        void GetCount(out uint count);
        void GetAt(uint index, out Key key);
        void GetValue(ref Key key, out Value value);
        void SetValue(ref Key key, ref Value value);
        void Commit();
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SHGetPropertyStoreFromParsingName(string path, IntPtr context, int flags, ref Guid iid,
        [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);

    static Key AppId = new Key { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 };

    static IPropertyStore Open(string path, int flags) {
        Guid iid = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, flags, ref iid, out store);
        return store;
    }

    public static void Set(string path, string id) {
        IPropertyStore store = Open(path, 2);                       // read and write
        Value v = new Value { Type = 31, Text = Marshal.StringToCoTaskMemUni(id) };
        try { store.SetValue(ref AppId, ref v); store.Commit(); }
        finally { Marshal.FreeCoTaskMem(v.Text); Marshal.ReleaseComObject(store); }
    }

    public static string Get(string path) {
        IPropertyStore store = Open(path, 0);
        try {
            Value v;
            store.GetValue(ref AppId, out v);
            return v.Type == 31 ? Marshal.PtrToStringUni(v.Text) : null;
        }
        finally { Marshal.ReleaseComObject(store); }
    }
}
'@
[AppIdOfLink]::Set($link, $appId)
if ([AppIdOfLink]::Get($link) -ne $appId) { throw 'Windows did not keep the app id of the shortcut.' }

"Color Assistant is in the Start menu : $link"
'To pin it : Start, type Color Assistant, right-click, Pin to taskbar.'
