"""
Windows サービス（LocalSystem / セッション0）＋ コンソールセッション SYSTEM ワーカー管理モジュール。
TeamViewer / RustDesk と同じ Windows 正規方式により、Windows Hello の PIN 入力・UAC・ロック画面
（セキュアデスクトップ Winlogon）の表示およびリモート操作を実現する。
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, WINFUNCTYPE, byref, c_int, c_uint, c_ulong, c_void_p, c_wchar_p, sizeof, wintypes
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from app.paths import get_shared_data_dir

SERVICE_NAME = "PCCastService"
SERVICE_DISPLAY_NAME = "PC キャスト操作 サービス"
SERVICE_DESCRIPTION = (
    "iPad等からPC画面キャスト・リモート操作（Windows Hello / UAC / ロック画面対応）を提供するサービスです。"
)

INSTALL_DIR = Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "PCCastServer"
INSTALL_EXE = INSTALL_DIR / "PCCastServer.exe"

# Win32 SCM / Service 定数
_SC_MANAGER_CONNECT = 0x0001
_SERVICE_QUERY_STATUS = 0x0004
_SERVICE_WIN32_OWN_PROCESS = 0x00000010
_SERVICE_START_PENDING = 0x00000002
_SERVICE_STOP_PENDING = 0x00000003
_SERVICE_RUNNING = 0x00000004
_SERVICE_STOPPED = 0x00000001
_SERVICE_ACCEPT_STOP = 0x00000001
_SERVICE_ACCEPT_SHUTDOWN = 0x00000004
_SERVICE_ACCEPT_SESSIONCHANGE = 0x00000080
_SERVICE_CONTROL_STOP = 0x00000001
_SERVICE_CONTROL_INTERROGATE = 0x00000004
_SERVICE_CONTROL_SHUTDOWN = 0x00000005
_SERVICE_CONTROL_SESSIONCHANGE = 0x0000000E
_NO_ERROR = 0

# Token / Process 定数
_TOKEN_ALL_ACCESS = 0x000F01FF
_MAXIMUM_ALLOWED = 0x02000000
_SECURITY_IDENTIFICATION = 2
_TOKEN_PRIMARY = 1
_TOKEN_SESSION_ID = 12
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_NORMAL_PRIORITY_CLASS = 0x00000020
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0
_WAIT_OBJECT_0 = 0x00000000
_STILL_ACTIVE = 259


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


_SERVICE_MAIN_FUNC = WINFUNCTYPE(None, wintypes.DWORD, POINTER(c_wchar_p))
_HANDLER_EX_FUNC = WINFUNCTYPE(wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, c_void_p, c_void_p)


class _SERVICE_TABLE_ENTRYW(ctypes.Structure):
    _fields_ = [
        ("lpServiceName", c_wchar_p),
        ("lpServiceProc", _SERVICE_MAIN_FUNC),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", c_wchar_p),
        ("lpDesktop", c_wchar_p),
        ("lpTitle", c_wchar_p),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _runtime_state_path() -> Path:
    return get_shared_data_dir() / "runtime_state.json"


def _service_log_path() -> Path:
    return get_shared_data_dir() / "service.log"


def _log_service(msg: str) -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        p = _service_log_path()
        # ログ肥大化防止（512KB超でローテーション）
        if p.exists() and p.stat().st_size > 512 * 1024:
            p.write_text("", encoding="utf-8")
        with p.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def read_runtime_state() -> dict[str, Any] | None:
    """稼働中サービスワーカーが書き出したランタイム状態を読み込む。"""
    p = _runtime_state_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        # 20秒以上更新されていなければ失効とみなす
        if time.time() - float(data.get("updated_at", 0.0)) > 20.0:
            return None
        return data
    except Exception:
        return None


def write_runtime_state(state: dict[str, Any]) -> None:
    """サービスワーカーのランタイム状態を共有ディレクトリへ原子的に書き出す。"""
    p = _runtime_state_path()
    tmp = p.with_suffix(".tmp")
    payload = dict(state)
    payload["updated_at"] = time.time()
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        try:
            p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


def clear_runtime_state() -> None:
    try:
        _runtime_state_path().unlink(missing_ok=True)
    except Exception:
        pass


def get_service_status() -> dict[str, Any]:
    """
    PCCastService の登録・稼働状態とランタイム情報を取得する（管理者権限不要）。
    """
    installed = False
    running = False
    state_code = 0
    if sys.platform == "win32":
        advapi32 = ctypes.windll.advapi32
        advapi32.OpenSCManagerW.argtypes = [c_wchar_p, c_wchar_p, wintypes.DWORD]
        advapi32.OpenSCManagerW.restype = wintypes.HANDLE
        advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, c_wchar_p, wintypes.DWORD]
        advapi32.OpenServiceW.restype = wintypes.HANDLE
        advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, POINTER(_SERVICE_STATUS)]
        advapi32.QueryServiceStatus.restype = wintypes.BOOL
        advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
        advapi32.CloseServiceHandle.restype = wintypes.BOOL

        scm = advapi32.OpenSCManagerW(None, None, _SC_MANAGER_CONNECT)
        if scm:
            try:
                svc = advapi32.OpenServiceW(scm, SERVICE_NAME, _SERVICE_QUERY_STATUS)
                if svc:
                    installed = True
                    try:
                        st = _SERVICE_STATUS()
                        if advapi32.QueryServiceStatus(svc, byref(st)):
                            state_code = int(st.dwCurrentState)
                            running = state_code == _SERVICE_RUNNING
                    finally:
                        advapi32.CloseServiceHandle(svc)
            finally:
                advapi32.CloseServiceHandle(scm)

    rt = read_runtime_state() if running else None
    return {
        "installed": installed,
        "running": running,
        "state_code": state_code,
        "install_exe": str(INSTALL_EXE),
        "runtime": rt,
    }


def is_service_running() -> bool:
    return bool(get_service_status().get("running", False))


def _run_sc(args: list[str], timeout: float = 15.0) -> tuple[int, str]:
    try:
        cp = subprocess.run(
            ["sc.exe", *args],
            capture_output=True,
            text=True,
            encoding="cp932",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        out = ((cp.stdout or "") + "\n" + (cp.stderr or "")).strip()
        return cp.returncode, out
    except Exception as exc:
        return -1, str(exc)


def _enable_software_sas() -> None:
    """SYSTEM サービスから Ctrl+Alt+Del (SendSAS) を送信できるよう Windows ポリシーを有効化する。"""
    try:
        import winreg

        key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE) as key:
            # 1 = サービスからの Software SAS 生成を許可
            winreg.SetValueEx(key, "SoftwareSASGeneration", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


def _resolve_service_binary_command(source_exe: Path | None = None) -> tuple[bool, str, str]:
    """
    サービス登録用の binPath を確定する。
    EXE 実行時は C:\\Program Files\\PCCastServer\\PCCastServer.exe へコピーして OneDrive 権限問題を回避する。
    """
    if source_exe is not None and source_exe.exists() and source_exe.suffix.lower() == ".exe":
        INSTALL_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if source_exe.resolve() != INSTALL_EXE.resolve():
                shutil.copy2(source_exe, INSTALL_EXE)
        except Exception as exc:
            return False, "", f"EXE のコピーに失敗しました: {exc}"
        return True, f'"{INSTALL_EXE}" --service', str(INSTALL_EXE)

    if getattr(sys, "frozen", False):
        cur_exe = Path(sys.executable).resolve()
        INSTALL_DIR.mkdir(parents=True, exist_ok=True)
        try:
            if cur_exe != INSTALL_EXE.resolve():
                shutil.copy2(cur_exe, INSTALL_EXE)
        except Exception as exc:
            return False, "", f"EXE のコピーに失敗しました: {exc}"
        return True, f'"{INSTALL_EXE}" --service', str(INSTALL_EXE)

    # 開発環境（Python スクリプト直接実行時）
    py_exe = Path(sys.executable).resolve()
    script = Path(__file__).resolve().parent.parent / "run.py"
    return True, f'"{py_exe}" "{script}" --service', str(py_exe)


def install_service(source_exe: Path | None = None) -> tuple[bool, str]:
    """Windows サービス PCCastService を登録・起動する（管理者権限が必要）。"""
    # 既存のサービスが稼働中なら停止してから上書き
    st = get_service_status()
    if st["installed"] and st["running"]:
        _run_sc(["stop", SERVICE_NAME])
        for _ in range(25):
            if not is_service_running():
                break
            time.sleep(0.2)

    ok_bin, bin_path, target_exe = _resolve_service_binary_command(source_exe)
    if not ok_bin:
        return False, target_exe

    # 共有データディレクトリの初期移行を先に実施
    get_shared_data_dir()

    if st["installed"]:
        rc, out = _run_sc(["config", SERVICE_NAME, "binPath=", bin_path, "start=", "auto", "obj=", "LocalSystem"])
    else:
        rc, out = _run_sc(
            [
                "create",
                SERVICE_NAME,
                "binPath=",
                bin_path,
                "start=",
                "auto",
                "obj=",
                "LocalSystem",
                "DisplayName=",
                SERVICE_DISPLAY_NAME,
            ]
        )
    if rc != 0:
        return False, f"サービス登録に失敗しました (code={rc}): {out}"

    _run_sc(["description", SERVICE_NAME, SERVICE_DESCRIPTION])
    _run_sc(["failure", SERVICE_NAME, "reset=", "86400", "actions=", "restart/3000/restart/5000/restart/10000"])
    _enable_software_sas()

    try:
        from app.config import config
        from app.network import add_firewall_allow_rule

        add_firewall_allow_rule(config.port)
    except Exception:
        pass

    rc_start, out_start = _run_sc(["start", SERVICE_NAME])
    if rc_start != 0 and "1056" not in out_start:
        return False, f"サービスは登録されましたが起動に失敗しました: {out_start}"

    # ワーカー起動を最大8秒待機
    for _ in range(40):
        if is_service_running() and read_runtime_state() is not None:
            break
        time.sleep(0.2)

    return True, f"Windows サービス（{SERVICE_DISPLAY_NAME}）を登録・起動しました。\nWindows Hello・UAC・ロック画面の操作に対応します。"


def uninstall_service() -> tuple[bool, str]:
    """Windows サービス PCCastService を停止・削除し、Program Files 内のコピーを削除する。"""
    st = get_service_status()
    if not st["installed"]:
        clear_runtime_state()
        return True, "Windows サービスは登録されていません。"

    _run_sc(["stop", SERVICE_NAME])
    for _ in range(30):
        if not is_service_running():
            break
        time.sleep(0.2)

    rc, out = _run_sc(["delete", SERVICE_NAME])
    clear_runtime_state()
    if rc != 0:
        return False, f"サービス削除に失敗しました (code={rc}): {out}"

    # 自分自身以外であれば Program Files 内の EXE をクリーンアップ
    try:
        cur = Path(sys.executable).resolve()
        if INSTALL_EXE.exists() and cur != INSTALL_EXE.resolve():
            INSTALL_EXE.unlink(missing_ok=True)
        if INSTALL_DIR.exists() and not any(INSTALL_DIR.iterdir()):
            INSTALL_DIR.rmdir()
    except Exception:
        pass

    return True, "Windows サービスを停止・解除しました。"


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _build_elevated_ps_script(
    action: str,
    result_file: Path,
    source_exe: Path | None,
    port: int,
) -> str:
    """
    サービス登録・解除・開始・停止を非表示 PowerShell で実行するスクリプトを生成する。
    PCCastServer.exe 自体を昇格起動しないため、PyInstaller スプラッシュ画面が表示されず高速に完了する。
    """
    def _ps_quote(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    svc_name = _ps_quote(SERVICE_NAME)
    disp_name = _ps_quote(SERVICE_DISPLAY_NAME)
    desc = _ps_quote(SERVICE_DESCRIPTION)
    inst_dir = _ps_quote(str(INSTALL_DIR))
    inst_exe = _ps_quote(str(INSTALL_EXE))
    src_str = _ps_quote(str(source_exe)) if source_exe else "''"
    rt_file = _ps_quote(str(_runtime_state_path()))
    res_file = _ps_quote(str(result_file))
    act = _ps_quote(action)
    is_frozen = "$true" if getattr(sys, "frozen", False) else "$false"
    py_exe = _ps_quote(str(Path(sys.executable).resolve()))
    run_py = _ps_quote(str(Path(__file__).resolve().parent.parent / "run.py"))

    return f"""$ErrorActionPreference = 'Stop'
$svcName = {svc_name}
$dispName = {disp_name}
$desc = {desc}
$instDir = {inst_dir}
$instExe = {inst_exe}
$srcExe = {src_str}
$rtFile = {rt_file}
$resFile = {res_file}
$action = {act}
$isFrozen = {is_frozen}
$pyExe = {py_exe}
$runPy = {run_py}
$port = {int(port)}

function Write-Result([bool]$ok, [string]$msg) {{
    $obj = @{{ ok = $ok; message = $msg }}
    $json = $obj | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($resFile, $json, [System.Text.UTF8Encoding]::new($false))
}}

function Invoke-Sc([string]$rawArgs) {{
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'sc.exe'
    $psi.Arguments = $rawArgs
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $stdout = $p.StandardOutput.ReadToEnd()
    $stderr = $p.StandardError.ReadToEnd()
    $p.WaitForExit()
    $text = ($stdout + "`n" + $stderr).Trim()
    return @{{ Code = $p.ExitCode; Output = $text }}
}}

function Stop-ServiceWait([string]$name) {{
    $s = Get-Service -Name $name -ErrorAction SilentlyContinue
    if ($s -and $s.Status -ne 'Stopped') {{
        Invoke-Sc "stop $name" | Out-Null
        for ($i = 0; $i -lt 30; $i++) {{
            Start-Sleep -Milliseconds 200
            $s = Get-Service -Name $name -ErrorAction SilentlyContinue
            if (-not $s -or $s.Status -eq 'Stopped') {{ break }}
        }}
    }}
}}

try {{
    if ($action -eq 'install') {{
        $exists = Get-Service -Name $svcName -ErrorAction SilentlyContinue
        if ($exists) {{
            Stop-ServiceWait $svcName
        }}
        if ($isFrozen -and $srcExe -and (Test-Path $srcExe)) {{
            New-Item -ItemType Directory -Path $instDir -Force | Out-Null
            if ([System.IO.Path]::GetFullPath($srcExe).ToLower() -ne [System.IO.Path]::GetFullPath($instExe).ToLower()) {{
                # サービス停止直後は子プロセス終了までロックが残る場合があるためリトライする
                $copied = $false
                for ($r = 0; $r -lt 10; $r++) {{
                    try {{
                        Copy-Item -Path $srcExe -Destination $instExe -Force
                        $copied = $true
                        break
                    }} catch {{
                        Start-Sleep -Milliseconds 300
                    }}
                }}
                if (-not $copied) {{
                    Copy-Item -Path $srcExe -Destination $instExe -Force
                }}
            }}
            $binPath = '"' + $instExe + '" --service'
        }} else {{
            $binPath = '"' + $pyExe + '" "' + $runPy + '" --service'
        }}

        $binPathEsc = $binPath.Replace('"', '\\"')
        $dispNameEsc = $dispName.Replace('"', '\\"')
        $descEsc = $desc.Replace('"', '\\"')

        if ($exists) {{
            $res = Invoke-Sc "config $svcName binPath= `"$binPathEsc`" start= auto obj= LocalSystem DisplayName= `"$dispNameEsc`""
        }} else {{
            $res = Invoke-Sc "create $svcName binPath= `"$binPathEsc`" start= auto obj= LocalSystem DisplayName= `"$dispNameEsc`""
        }}
        if ($res.Code -ne 0) {{
            Write-Result $false ("サービス登録に失敗しました: " + $res.Output)
            exit 1
        }}
        Invoke-Sc "description $svcName `"$descEsc`"" | Out-Null
        Invoke-Sc "failure $svcName reset= 86400 actions= restart/3000/restart/5000/restart/10000" | Out-Null

        # Software SAS (Ctrl+Alt+Del) 許可
        $polPath = 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Policies\\System'
        if (-not (Test-Path $polPath)) {{ New-Item -Path $polPath -Force | Out-Null }}
        New-ItemProperty -Path $polPath -Name 'SoftwareSASGeneration' -Value 1 -PropertyType DWord -Force | Out-Null

        # ファイアウォール許可ルール
        $ruleName = "PCCastServer_TCP_$port"
        & netsh advfirewall firewall delete rule name=$ruleName 2>$null | Out-Null
        & netsh advfirewall firewall add rule name=$ruleName dir=in action=allow protocol=TCP localport=$port | Out-Null

        $startRes = Invoke-Sc "start $svcName"
        if ($startRes.Code -ne 0 -and ($startRes.Output -notmatch '1056')) {{
            Write-Result $false ("サービスは登録されましたが起動に失敗しました: " + $startRes.Output)
            exit 1
        }}
        Write-Result $true "Windows サービス（$dispName）を登録・起動しました。`nWindows Hello・UAC・ロック画面の操作に対応します。"
        exit 0
    }}
    elseif ($action -eq 'uninstall') {{
        $exists = Get-Service -Name $svcName -ErrorAction SilentlyContinue
        if (-not $exists) {{
            if (Test-Path $rtFile) {{ Remove-Item $rtFile -Force -ErrorAction SilentlyContinue }}
            Write-Result $true "Windows サービスは登録されていません。"
            exit 0
        }}
        Stop-ServiceWait $svcName
        $res = Invoke-Sc "delete $svcName"
        if (Test-Path $rtFile) {{ Remove-Item $rtFile -Force -ErrorAction SilentlyContinue }}
        if ($res.Code -ne 0) {{
            Write-Result $false ("サービス削除に失敗しました: " + $res.Output)
            exit 1
        }}
        if ($srcExe -and (Test-Path $instExe)) {{
            if ([System.IO.Path]::GetFullPath($srcExe).ToLower() -ne [System.IO.Path]::GetFullPath($instExe).ToLower()) {{
                Remove-Item $instExe -Force -ErrorAction SilentlyContinue
            }}
        }}
        if ((Test-Path $instDir) -and -not (Get-ChildItem $instDir -ErrorAction SilentlyContinue)) {{
            Remove-Item $instDir -Force -ErrorAction SilentlyContinue
        }}
        Write-Result $true "Windows サービスを停止・解除しました。"
        exit 0
    }}
    elseif ($action -eq 'start') {{
        $res = Invoke-Sc "start $svcName"
        if ($res.Code -eq 0 -or ($res.Output -match '1056')) {{
            Write-Result $true "サービスを開始しました。"
            exit 0
        }}
        Write-Result $false $res.Output
        exit 1
    }}
    elseif ($action -eq 'stop') {{
        Stop-ServiceWait $svcName
        Write-Result $true "サービスを停止しました。"
        exit 0
    }}
    else {{
        Write-Result $false ("不明なアクション: " + $action)
        exit 1
    }}
}} catch {{
    Write-Result $false $_.Exception.Message
    exit 1
}}
"""


def run_elevated_service_action(action: str) -> tuple[bool, str]:
    """
    GUI（通常ユーザー権限）から UAC 昇格経由でサービス登録・解除を実行する。
    非表示の PowerShell スクリプトで実行することで、登録・解除中の不要なスプラッシュ画面表示を完全に防止する。
    """
    action = action.strip().lower()
    if action not in ("install", "uninstall", "start", "stop"):
        return False, f"不明なアクション: {action}"

    # 共有データディレクトリの初期移行を通常ユーザー側で先に済ませておく
    get_shared_data_dir()

    src_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
    if _is_admin():
        if action == "install":
            return install_service(src_exe)
        if action == "uninstall":
            return uninstall_service()
        if action == "start":
            rc, out = _run_sc(["start", SERVICE_NAME])
            return (rc == 0 or "1056" in out), out or "サービスを開始しました"
        if action == "stop":
            rc, out = _run_sc(["stop", SERVICE_NAME])
            return (rc == 0 or "1062" in out), out or "サービスを停止しました"

    from app.config import config

    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    result_file = Path(tempfile.gettempdir()) / f"pccast_svc_{stamp}.json"
    script_file = Path(tempfile.gettempdir()) / f"pccast_svc_{stamp}.ps1"
    ps_code = _build_elevated_ps_script(action, result_file, src_exe, config.port)
    # Windows PowerShell 5.1 で日本語が文字化けしないよう UTF-8 (BOM付き) で書き出す
    script_file.write_text(ps_code, encoding="utf-8-sig")

    ps_exe = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    params = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script_file}"'

    # ShellExecuteExW で昇格実行して完了待機
    class _SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", c_wchar_p),
            ("lpFile", c_wchar_p),
            ("lpParameters", c_wchar_p),
            ("lpDirectory", c_wchar_p),
            ("nShow", c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", c_void_p),
            ("lpClass", c_wchar_p),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = ps_exe
    sei.lpParameters = params
    sei.nShow = _SW_HIDE

    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    try:
        if not shell32.ShellExecuteExW(byref(sei)):
            return False, "管理者権限の確認（UAC）がキャンセルされました。"

        if sei.hProcess:
            try:
                kernel32.WaitForSingleObject(sei.hProcess, 60000)
            finally:
                kernel32.CloseHandle(sei.hProcess)

        if result_file.exists():
            try:
                data = json.loads(result_file.read_text(encoding="utf-8"))
                ok = bool(data.get("ok", False))
                msg = str(data.get("message", ""))
                if ok and action in ("install", "start"):
                    # サービスワーカーの起動完了を最大8秒待機
                    for _ in range(40):
                        if is_service_running() and read_runtime_state() is not None:
                            break
                        time.sleep(0.2)
                return ok, msg
            except Exception:
                pass
        return False, "サービス操作の結果を取得できませんでした。"
    finally:
        script_file.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)


def run_service_action_cli(argv: list[str]) -> int:
    """`--service-action <action>` で呼び出された昇格プロセス用エントリーポイント。"""
    action = ""
    result_file = ""
    source_exe = ""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--service-action" and i + 1 < len(argv):
            action = argv[i + 1].strip().lower()
            i += 2
        elif tok == "--result-file" and i + 1 < len(argv):
            result_file = argv[i + 1]
            i += 2
        elif tok == "--source-exe" and i + 1 < len(argv):
            source_exe = argv[i + 1]
            i += 2
        else:
            i += 1

    ok = False
    msg = f"不明なアクション: {action}"
    src_path = Path(source_exe) if source_exe else None
    if action == "install":
        ok, msg = install_service(src_path)
    elif action == "uninstall":
        ok, msg = uninstall_service()
    elif action == "start":
        rc, out = _run_sc(["start", SERVICE_NAME])
        ok = rc == 0 or "1056" in out
        msg = "サービスを開始しました。" if ok else out
    elif action == "stop":
        rc, out = _run_sc(["stop", SERVICE_NAME])
        ok = rc == 0 or "1062" in out
        msg = "サービスを停止しました。" if ok else out

    if result_file:
        try:
            Path(result_file).write_text(
                json.dumps({"ok": ok, "message": msg}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
    return 0 if ok else 1


# ==================== セッション 0 サービス本体 (--service) ====================


def _spawn_system_agent_in_session(session_id: int) -> tuple[int | None, int | None]:
    """
    サービス自身の SYSTEM トークンを複製して指定コンソールセッション ID に割り当て、
    `PCCastServer.exe --system-agent` を起動する。
    戻り値: (hProcess, pid)
    """
    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32

    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        c_void_p,
        c_int,
        c_int,
        POINTER(wintypes.HANDLE),
    ]
    advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, c_int, c_void_p, wintypes.DWORD]
    advapi32.SetTokenInformation.restype = wintypes.BOOL
    advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE,
        c_wchar_p,
        c_wchar_p,
        c_void_p,
        c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        c_void_p,
        c_wchar_p,
        POINTER(_STARTUPINFOW),
        POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessAsUserW.restype = wintypes.BOOL

    h_token = wintypes.HANDLE()
    h_dup = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_ALL_ACCESS, byref(h_token)):
            _log_service(f"OpenProcessToken failed: err={ctypes.get_last_error()}")
            return None, None

        if not advapi32.DuplicateTokenEx(
            h_token,
            _MAXIMUM_ALLOWED,
            None,
            _SECURITY_IDENTIFICATION,
            _TOKEN_PRIMARY,
            byref(h_dup),
        ):
            _log_service(f"DuplicateTokenEx failed: err={ctypes.get_last_error()}")
            return None, None

        sid = wintypes.DWORD(session_id)
        if not advapi32.SetTokenInformation(h_dup, _TOKEN_SESSION_ID, byref(sid), sizeof(sid)):
            _log_service(f"SetTokenInformation(TokenSessionId={session_id}) failed: err={ctypes.get_last_error()}")
            return None, None

        if getattr(sys, "frozen", False):
            app_exe = str(Path(sys.executable).resolve())
            cmd = f'"{app_exe}" --system-agent'
            cwd = str(Path(app_exe).parent)
        else:
            app_exe = str(Path(sys.executable).resolve())
            script = str(Path(__file__).resolve().parent.parent / "run.py")
            cmd = f'"{app_exe}" "{script}" --system-agent'
            cwd = str(Path(script).parent)

        si = _STARTUPINFOW()
        si.cb = sizeof(_STARTUPINFOW)
        si.lpDesktop = "winsta0\\default"
        si.dwFlags = _STARTF_USESHOWWINDOW
        si.wShowWindow = _SW_HIDE

        pi = _PROCESS_INFORMATION()
        cmd_buf = ctypes.create_unicode_buffer(cmd)
        flags = _CREATE_NO_WINDOW | _NORMAL_PRIORITY_CLASS
        ok = advapi32.CreateProcessAsUserW(
            h_dup,
            None,
            cmd_buf,
            None,
            None,
            False,
            flags,
            None,
            cwd,
            byref(si),
            byref(pi),
        )
        if not ok:
            _log_service(f"CreateProcessAsUserW failed: err={ctypes.get_last_error()} cmd={cmd}")
            return None, None

        kernel32.CloseHandle(pi.hThread)
        _log_service(f"Spawned system-agent pid={pi.dwProcessId} in session={session_id}")
        return int(pi.hProcess), int(pi.dwProcessId)
    finally:
        if h_dup.value:
            kernel32.CloseHandle(h_dup)
        if h_token.value:
            kernel32.CloseHandle(h_token)


def _terminate_process_handle(h_proc: int | None) -> None:
    if not h_proc:
        return
    kernel32 = ctypes.windll.kernel32
    try:
        kernel32.TerminateProcess(wintypes.HANDLE(h_proc), 0)
        kernel32.WaitForSingleObject(wintypes.HANDLE(h_proc), 3000)
    except Exception:
        pass
    try:
        kernel32.CloseHandle(wintypes.HANDLE(h_proc))
    except Exception:
        pass


def _is_process_alive(h_proc: int | None) -> bool:
    if not h_proc:
        return False
    code = wintypes.DWORD(0)
    if ctypes.windll.kernel32.GetExitCodeProcess(wintypes.HANDLE(h_proc), byref(code)):
        return code.value == _STILL_ACTIVE
    return False


def run_windows_service() -> None:
    """Windows SCM から `--service` で起動されるサービス本体エントリーポイント。"""
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32

    advapi32.RegisterServiceCtrlHandlerExW.argtypes = [c_wchar_p, _HANDLER_EX_FUNC, c_void_p]
    advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
    advapi32.SetServiceStatus.argtypes = [wintypes.HANDLE, POINTER(_SERVICE_STATUS)]
    advapi32.SetServiceStatus.restype = wintypes.BOOL
    advapi32.StartServiceCtrlDispatcherW.argtypes = [POINTER(_SERVICE_TABLE_ENTRYW)]
    advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL
    kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD

    stop_event = threading.Event()
    session_changed_event = threading.Event()
    status_handle: list[int] = [0]
    svc_status = _SERVICE_STATUS(
        dwServiceType=_SERVICE_WIN32_OWN_PROCESS,
        dwCurrentState=_SERVICE_START_PENDING,
        dwControlsAccepted=0,
        dwWin32ExitCode=_NO_ERROR,
        dwServiceSpecificExitCode=0,
        dwCheckPoint=0,
        dwWaitHint=3000,
    )

    def _report_status(state: int, wait_hint: int = 0) -> None:
        svc_status.dwCurrentState = state
        svc_status.dwWaitHint = wait_hint
        if state == _SERVICE_RUNNING:
            svc_status.dwControlsAccepted = (
                _SERVICE_ACCEPT_STOP | _SERVICE_ACCEPT_SHUTDOWN | _SERVICE_ACCEPT_SESSIONCHANGE
            )
        else:
            svc_status.dwControlsAccepted = 0
        if status_handle[0]:
            advapi32.SetServiceStatus(wintypes.HANDLE(status_handle[0]), byref(svc_status))

    def _ctrl_handler(control: int, _event_type: int, _event_data: int, _context: int) -> int:
        if control in (_SERVICE_CONTROL_STOP, _SERVICE_CONTROL_SHUTDOWN):
            _log_service(f"Received stop/shutdown control={control}")
            _report_status(_SERVICE_STOP_PENDING, 5000)
            stop_event.set()
            return _NO_ERROR
        if control == _SERVICE_CONTROL_SESSIONCHANGE:
            session_changed_event.set()
            return _NO_ERROR
        if control == _SERVICE_CONTROL_INTERROGATE:
            return _NO_ERROR
        return _NO_ERROR

    ctrl_cb = _HANDLER_EX_FUNC(_ctrl_handler)

    def _service_main(_argc: int, _argv: Any) -> None:
        _log_service("PCCastService starting...")
        h = advapi32.RegisterServiceCtrlHandlerExW(SERVICE_NAME, ctrl_cb, None)
        if not h:
            _log_service("RegisterServiceCtrlHandlerExW failed")
            return
        status_handle[0] = int(h)
        _report_status(_SERVICE_RUNNING)

        agent_handle: int | None = None
        agent_session: int = -1
        try:
            while not stop_event.is_set():
                active_sid = int(kernel32.WTSGetActiveConsoleSessionId())
                # 0xFFFFFFFF = アクティブコンソールセッション未確定
                if active_sid == 0xFFFFFFFF:
                    stop_event.wait(1.0)
                    continue

                need_respawn = (
                    agent_handle is None
                    or not _is_process_alive(agent_handle)
                    or agent_session != active_sid
                )
                if need_respawn:
                    if agent_handle is not None:
                        _log_service(f"Respawning system-agent (old_sid={agent_session}, new_sid={active_sid})")
                        _terminate_process_handle(agent_handle)
                        agent_handle = None
                    agent_handle, _pid = _spawn_system_agent_in_session(active_sid)
                    agent_session = active_sid if agent_handle is not None else -1

                session_changed_event.clear()
                stop_event.wait(1.5)
        except Exception as exc:
            _log_service(f"Service loop error: {exc}")
        finally:
            _terminate_process_handle(agent_handle)
            clear_runtime_state()
            _log_service("PCCastService stopped.")
            _report_status(_SERVICE_STOPPED)

    svc_main_cb = _SERVICE_MAIN_FUNC(_service_main)
    table = (_SERVICE_TABLE_ENTRYW * 2)(
        _SERVICE_TABLE_ENTRYW(SERVICE_NAME, svc_main_cb),
        _SERVICE_TABLE_ENTRYW(None, _SERVICE_MAIN_FUNC(0)),
    )
    if not advapi32.StartServiceCtrlDispatcherW(table):
        _log_service(f"StartServiceCtrlDispatcherW failed: err={ctypes.get_last_error()}")


# ==================== コンソールセッション SYSTEM ワーカー (--system-agent) ====================


def run_system_agent() -> None:
    """
    サービスからアクティブコンソールセッションへ SYSTEM 権限で起動されるサーバーワーカー本体。
    Uvicorn + FastAPI を稼働させ、runtime_state.json で通常ユーザー GUI と連携する。
    """
    import uvicorn

    import app.main as app_main
    from app.config import config
    from app.network import detect_network
    from app.power_keepalive import power_keepalive_manager
    from app.tls import ensure_self_signed_cert

    _log_service(f"system-agent started pid={os.getpid()}")

    # スリープ抑止を常時有効化
    if power_keepalive_manager.enabled:
        power_keepalive_manager.activate()

    # ローカル GUI 管理連携用の共有キーを登録
    admin_key = secrets.token_urlsafe(24)
    app_main.set_local_admin_key(admin_key)

    stop_hb = threading.Event()

    def _heartbeat_loop() -> None:
        while not stop_hb.is_set():
            write_runtime_state(
                {
                    "pid": os.getpid(),
                    "pin": config.pin,
                    "port": config.port,
                    "use_https": config.use_https,
                    "clients": app_main.active_client_count,
                    "admin_key": admin_key,
                    "mode": "service",
                }
            )
            stop_hb.wait(3.0)

    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True, name="AgentHeartbeat")
    hb_thread.start()

    try:
        summary = detect_network()
        ssl_kwargs: dict[str, Any] = {}
        if config.use_https:
            cert, key = ensure_self_signed_cert(summary.ips)
            ssl_kwargs = {"ssl_certfile": cert, "ssl_keyfile": key}

        uvicorn.run(
            app_main.app,
            host=config.host,
            port=config.port,
            log_level="warning",
            log_config=None,
            access_log=False,
            ws_ping_interval=20.0,
            ws_ping_timeout=20.0,
            **ssl_kwargs,
        )
    except Exception as exc:
        _log_service(f"system-agent error: {exc}")
    finally:
        stop_hb.set()
        power_keepalive_manager.deactivate()
        clear_runtime_state()
        _log_service("system-agent exited.")
