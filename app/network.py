"""Windows ネットワークインターフェース検出・物理LAN優先ソート・VPN検知モジュール。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import ipaddress
import socket
import subprocess
from dataclasses import dataclass
from typing import Literal

InterfaceCategory = Literal["ethernet", "wifi", "mesh_vpn", "vpn", "virtual", "other"]

# Windows IP Helper API 定数
AF_INET = 2
GAA_FLAG_SKIP_ANYCAST = 0x0002
GAA_FLAG_SKIP_MULTICAST = 0x0004
GAA_FLAG_SKIP_DNS_SERVER = 0x0008
ERROR_BUFFER_OVERFLOW = 111
NO_ERROR = 0

IF_OPER_STATUS_UP = 1
IF_TYPE_ETHERNET_CSMACD = 6
IF_TYPE_IEEE80211 = 71
IF_TYPE_PROP_VIRTUAL = 53
IF_TYPE_TUNNEL = 131
IF_TYPE_SOFTWARE_LOOPBACK = 24

# キーワード定義（小文字）
_MESH_VPN_KEYWORDS = (
    "tailscale",
    "zerotier",
    "hamachi",
    "nebula",
)

_VPN_KEYWORDS = (
    "vpn",
    "wireguard",
    "wintun",
    "nordlynx",
    "nordvpn",
    "openvpn",
    "tap-windows",
    "expressvpn",
    "lightway",
    "proton",
    "mullvad",
    "surfshark",
    "cisco",
    "anyconnect",
    "forti",
    "globalprotect",
    "palo alto",
    "pulse secure",
    "ivanti",
    "sonicwall",
    "softether",
    "cloudflare warp",
    "warp",
    "wan miniport",
    "l2tp",
    "pptp",
    "ikev2",
    "sstp",
    "tunnel",
    "tun ",
    "tap ",
)

_VIRTUAL_KEYWORDS = (
    "hyper-v",
    "vethernet",
    "wsl",
    "virtualbox",
    "vmware",
    "vbox",
    "docker",
    "bluetooth",
    "npcap",
    "loopback",
    "teredo",
    "isatap",
    "virtual",
    "km-test",
)


@dataclass(frozen=True)
class NetworkInterface:
    """検出されたIPv4ネットワークインターフェース情報。"""

    ip: str
    name: str
    description: str
    category: InterfaceCategory
    label: str
    priority: int

    @property
    def display_text(self) -> str:
        """GUIドロップダウン表示用テキスト（例: [Wi-Fi] 192.168.0.5）。"""
        return f"[{self.label}] {self.ip}"


@dataclass(frozen=True)
class NetworkSummary:
    """ネットワーク全体の検出結果とVPN状態のサマリー。"""

    interfaces: list[NetworkInterface]
    vpn_active: bool
    vpn_names: list[str]
    has_physical_lan: bool

    @property
    def ips(self) -> list[str]:
        return [iface.ip for iface in self.interfaces] or ["127.0.0.1"]


# --- Windows iphlpapi.dll ctypes 構造体定義 ---

class _SOCKADDR_IN(ctypes.Structure):
    _fields_ = [
        ("sin_family", ctypes.c_ushort),
        ("sin_port", ctypes.c_ushort),
        ("sin_addr", ctypes.c_ubyte * 4),
        ("sin_zero", ctypes.c_char * 8),
    ]


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [
        ("lpSockaddr", ctypes.c_void_p),
        ("iSockaddrLength", ctypes.c_int),
    ]


class _IP_ADAPTER_UNICAST_ADDRESS(ctypes.Structure):
    pass


_IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
    ("Length", wintypes.ULONG),
    ("Flags", wintypes.DWORD),
    ("Next", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
    ("Address", _SOCKET_ADDRESS),
]


class _IP_ADAPTER_ADDRESSES(ctypes.Structure):
    pass


_IP_ADAPTER_ADDRESSES._fields_ = [
    ("Length", wintypes.ULONG),
    ("IfIndex", wintypes.DWORD),
    ("Next", ctypes.POINTER(_IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", wintypes.LPWSTR),
    ("Description", wintypes.LPWSTR),
    ("FriendlyName", wintypes.LPWSTR),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", wintypes.DWORD),
    ("Flags", wintypes.DWORD),
    ("Mtu", wintypes.DWORD),
    ("IfType", wintypes.DWORD),
    ("OperStatus", ctypes.c_int),
]


def _classify_adapter(name: str, description: str, if_type: int, ip: str) -> tuple[InterfaceCategory, str, int]:
    """アダプタ名・説明・種別・IPからカテゴリ、日本語ラベル、優先度スコアを判定する。"""
    combined = f"{name} {description}".lower()

    # メッシュVPN（Tailscale / ZeroTier など）
    if any(kw in combined for kw in _MESH_VPN_KEYWORDS):
        label = "Tailscale" if "tailscale" in combined else ("ZeroTier" if "zerotier" in combined else "メッシュVPN")
        return "mesh_vpn", label, 30

    # 通常VPN（WireGuard / NordLynx / OpenVPN / 企業VPN など）
    if any(kw in combined for kw in _VPN_KEYWORDS) or if_type == IF_TYPE_TUNNEL:
        return "vpn", "VPN", 70

    # Hyper-V / WSL / VMware / Bluetooth などの仮想NIC
    if any(kw in combined for kw in _VIRTUAL_KEYWORDS) or if_type == IF_TYPE_PROP_VIRTUAL:
        return "virtual", "仮想NIC", 90

    # 物理 Wi-Fi
    if if_type == IF_TYPE_IEEE80211 or "wi-fi" in combined or "wireless" in combined or "wlan" in combined:
        return "wifi", "Wi-Fi", 15

    # 物理 有線LAN
    if if_type == IF_TYPE_ETHERNET_CSMACD or "ethernet" in combined or "イーサネット" in combined:
        return "ethernet", "有線LAN", 10

    # IP帯域での補助判定（CGNAT 100.64.0.0/10 はVPN/Tailscaleの可能性が高い）
    try:
        addr = ipaddress.IPv4Address(ip)
        if addr in ipaddress.IPv4Network("100.64.0.0/10"):
            return "vpn", "VPN", 75
    except ValueError:
        pass

    return "other", "LAN", 45


def _is_usable_ipv4(ip: str) -> bool:
    """接続先候補として利用可能なIPv4アドレスかを判定する。"""
    if not ip or ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
        return False
    return True


def _get_adapters_via_iphlpapi() -> list[NetworkInterface]:
    """Windows iphlpapi.dll の GetAdaptersAddresses で稼働中IPv4インターフェース一覧を取得する。"""
    iphlpapi = ctypes.windll.iphlpapi
    func = iphlpapi.GetAdaptersAddresses
    func.argtypes = [
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
    ]
    func.restype = wintypes.ULONG

    flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER
    buf_len = wintypes.ULONG(16384)
    buf = ctypes.create_string_buffer(buf_len.value)

    ret = func(AF_INET, flags, None, buf, ctypes.byref(buf_len))
    if ret == ERROR_BUFFER_OVERFLOW:
        buf = ctypes.create_string_buffer(buf_len.value)
        ret = func(AF_INET, flags, None, buf, ctypes.byref(buf_len))
    if ret != NO_ERROR:
        raise OSError(f"GetAdaptersAddresses failed with code {ret}")

    results: list[NetworkInterface] = []
    seen_ips: set[str] = set()

    ptr = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES))
    while ptr:
        adapter = ptr.contents
        if adapter.OperStatus == IF_OPER_STATUS_UP and adapter.IfType != IF_TYPE_SOFTWARE_LOOPBACK:
            name = adapter.FriendlyName or ""
            desc = adapter.Description or ""
            if_type = int(adapter.IfType)

            uptr = adapter.FirstUnicastAddress
            while uptr:
                uaddr = uptr.contents
                sock_ptr = uaddr.Address.lpSockaddr
                if sock_ptr:
                    sa = ctypes.cast(sock_ptr, ctypes.POINTER(_SOCKADDR_IN)).contents
                    if sa.sin_family == AF_INET:
                        ip = ".".join(str(b) for b in sa.sin_addr)
                        if _is_usable_ipv4(ip) and ip not in seen_ips:
                            seen_ips.add(ip)
                            category, label, priority = _classify_adapter(name, desc, if_type, ip)
                            # 192.168.x.x は家庭用Wi-Fi/LANで最も一般的なため物理LAN内でわずかに優先
                            if category in ("ethernet", "wifi") and ip.startswith("192.168."):
                                priority -= 2
                            results.append(
                                NetworkInterface(
                                    ip=ip,
                                    name=name,
                                    description=desc,
                                    category=category,
                                    label=label,
                                    priority=priority,
                                )
                            )
                uptr = uaddr.Next
        ptr = adapter.Next

    return results


def _get_adapters_fallback() -> list[NetworkInterface]:
    """iphlpapi 取得失敗時のフォールバック（標準 socket 利用）。"""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary_ip = s.getsockname()[0]
            if _is_usable_ipv4(primary_ip):
                ips.append(primary_ip)
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_usable_ipv4(ip) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass

    return [
        NetworkInterface(
            ip=ip,
            name="Network",
            description="Fallback Socket",
            category="other",
            label="LAN",
            priority=20 if ip.startswith("192.168.") else 50,
        )
        for ip in ips
    ]


def detect_network() -> NetworkSummary:
    """稼働中の全IPv4インターフェースを検出し、物理LAN優先でソートして返す。"""
    try:
        interfaces = _get_adapters_via_iphlpapi()
    except Exception:
        interfaces = _get_adapters_fallback()

    if not interfaces:
        interfaces = _get_adapters_fallback()

    interfaces.sort(key=lambda x: (x.priority, x.ip))

    vpn_ifaces = [i for i in interfaces if i.category in ("vpn", "mesh_vpn")]
    vpn_names = [i.name or i.description or i.label for i in vpn_ifaces]
    has_physical = any(i.category in ("ethernet", "wifi") for i in interfaces)

    return NetworkSummary(
        interfaces=interfaces,
        vpn_active=bool(vpn_ifaces),
        vpn_names=vpn_names,
        has_physical_lan=has_physical,
    )


def get_mdns_hostname() -> str | None:
    """iPad/Mac/WindowsでIP変動の影響を受けずに接続できる .local ホスト名を返す。"""
    try:
        host = socket.gethostname().strip()
        if not host:
            return None
        # ASCIIの英数字・ハイフンのみのホスト名なら mDNS (.local) として安全に利用可能
        clean = host.rstrip(".")
        if clean.lower().endswith(".local"):
            clean = clean[:-6]
        if clean and all(c.isalnum() or c == "-" for c in clean):
            return f"{clean}.local"
    except Exception:
        pass
    return None


def add_firewall_allow_rule(port: int) -> tuple[bool, str]:
    """Windows ファイアウォールにプライベートネットワーク受信許可ルールを追加する（UAC昇格）。"""
    try:
        rule_name = f"PCCastServer_TCP_{port}"
        cmd = (
            f'netsh advfirewall firewall delete rule name="{rule_name}" >nul 2>&1 & '
            f'netsh advfirewall firewall add rule name="{rule_name}" dir=in action=allow '
            f'protocol=TCP localport={int(port)} profile=private'
        )
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", f"/c {cmd}", None, 0)
        if int(ret) > 32:
            return True, f"ポート {port} のファイアウォール許可を要求しました（確認画面で「はい」を押してください）。"
        return False, "管理者権限の確認がキャンセルされました。"
    except Exception as e:
        return False, f"ファイアウォール設定に失敗しました: {e}"


def check_firewall_port_status(port: int) -> str:
    """Windows ファイアウォールで対象ポートに関するルールがあるか簡易確認する。"""
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=creationflags,
            encoding="cp932",
            errors="ignore",
        )
        out = proc.stdout or ""
        if str(port) in out or "PCCastServer" in out or "python" in out.lower():
            return "許可ルールを検出（必要に応じてプライベート/パブリック両方を確認）"
        return "専用ポートルール未検出（初回接続時にWindowsの確認画面で許可してください）"
    except Exception:
        return "確認できませんでした"


def build_vpn_diagnostics_text(summary: NetworkSummary, port: int, tunnel_url: str | None = None) -> str:
    """GUIの診断ダイアログ向けレポートテキストを生成する。"""
    lines: list[str] = []
    lines.append("【ネットワーク検出結果】")
    if summary.interfaces:
        for iface in summary.interfaces:
            lines.append(f"  ・{iface.display_text}  ({iface.name})")
    else:
        lines.append("  ・利用可能なネットワークが見つかりませんでした")

    lines.append("")
    lines.append("【VPN 状態】")
    if summary.vpn_active:
        lines.append(f"  ・VPN 接続を検出しました: {', '.join(summary.vpn_names)}")
    else:
        lines.append("  ・VPN 接続は検出されていません")

    lines.append("")
    lines.append("【VPN迂回トンネル（外部公開URL）】")
    if tunnel_url:
        lines.append(f"  ・有効: {tunnel_url}")
    else:
        lines.append("  ・無効（LAN直接接続モード）")

    lines.append("")
    lines.append(f"【Windows ファイアウォール (ポート {port})】")
    lines.append(f"  ・{check_firewall_port_status(port)}")

    lines.append("")
    lines.append("【キャスト元がVPN ONで繋がらないときの対処法】")
    lines.append("  方法1（おすすめ・最も簡単）:")
    lines.append("    メイン画面の「VPN迂回URLを有効化」を押すと、VPNでLANが")
    lines.append("    遮断されていても通常ネットワークのiPad等から確実に接続できます。")
    lines.append("")
    lines.append("  方法2（同一Wi-Fiで超低遅延接続したい場合）:")
    lines.append("    1) 接続先ドロップダウンで [Wi-Fi] または [有線LAN] を選択")
    lines.append("    2) VPNアプリの設定で「ローカルネットワーク(LAN)を許可」をON")
    lines.append("       ・NordVPN: 設定 → 接続 → ローカルネットワーク検出をON")
    lines.append("       ・ExpressVPN: オプション → 一般 → ローカルネットワーク上のデバイスへのアクセスを許可")
    lines.append("       ・Surfshark: 設定 → VPN設定 → LAN上の他のデバイスから見えなくするをOFF")
    lines.append("       ・ProtonVPN / Mullvad: LAN共有 (Local network sharing) をON")
    lines.append("       ・WireGuard: AllowedIPs に自宅LAN帯域を除外、またはKill Switch解除")

    return "\n".join(lines)
