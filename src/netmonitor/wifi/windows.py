"""Leitura do Wi-Fi no Windows pela API WLAN nativa (wlanapi.dll)."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from .base import (
    WifiAccessDenied,
    WifiInfo,
    WifiReader,
    WifiUnavailable,
    band_from_freq,
    channel_from_freq,
    dbm_from_pct,
)

ERROR_SUCCESS = 0
ERROR_ACCESS_DENIED = 5
ERROR_SERVICE_NOT_ACTIVE = 1062

WLAN_STATE_CONNECTED = 1
OPCODE_CURRENT_CONNECTION = 7
OPCODE_CHANNEL_NUMBER = 8
OPCODE_RSSI = 0x10000102
DOT11_BSS_TYPE_ANY = 3

PHY_NAMES = {
    4: "802.11a",
    5: "802.11b",
    6: "802.11g",
    7: "Wi-Fi 4 (802.11n)",
    8: "Wi-Fi 5 (802.11ac)",
    9: "802.11ad",
    10: "Wi-Fi 6 (802.11ax)",
    11: "Wi-Fi 7 (802.11be)",
}

BSS_REFRESH_S = 30.0


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [
        ("InterfaceGuid", GUID),
        ("strInterfaceDescription", ctypes.c_wchar * 256),
        ("isState", ctypes.c_uint),
    ]


class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [
        ("dwNumberOfItems", wintypes.DWORD),
        ("dwIndex", wintypes.DWORD),
        ("InterfaceInfo", WLAN_INTERFACE_INFO * 1),
    ]


class DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]


class WLAN_ASSOCIATION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("dot11Ssid", DOT11_SSID),
        ("dot11BssType", ctypes.c_uint),
        ("dot11Bssid", ctypes.c_ubyte * 6),
        ("dot11PhyType", ctypes.c_uint),
        ("uDot11PhyIndex", wintypes.ULONG),
        ("wlanSignalQuality", wintypes.ULONG),
        ("ulRxRate", wintypes.ULONG),
        ("ulTxRate", wintypes.ULONG),
    ]


class WLAN_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("bSecurityEnabled", wintypes.BOOL),
        ("bOneXEnabled", wintypes.BOOL),
        ("dot11AuthAlgorithm", ctypes.c_uint),
        ("dot11CipherAlgorithm", ctypes.c_uint),
    ]


class WLAN_CONNECTION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("isState", ctypes.c_uint),
        ("wlanConnectionMode", ctypes.c_uint),
        ("strProfileName", ctypes.c_wchar * 256),
        ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES),
        ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES),
    ]


class WLAN_RATE_SET(ctypes.Structure):
    _fields_ = [("uRateSetLength", wintypes.ULONG), ("usRateSet", wintypes.USHORT * 126)]


class WLAN_BSS_ENTRY(ctypes.Structure):
    _fields_ = [
        ("dot11Ssid", DOT11_SSID),
        ("uPhyId", wintypes.ULONG),
        ("dot11Bssid", ctypes.c_ubyte * 6),
        ("dot11BssType", ctypes.c_uint),
        ("dot11BssPhyType", ctypes.c_uint),
        ("lRssi", wintypes.LONG),
        ("uLinkQuality", wintypes.ULONG),
        ("bInRegDomain", ctypes.c_ubyte),
        ("usBeaconPeriod", wintypes.USHORT),
        ("ullTimestamp", ctypes.c_ulonglong),
        ("ullHostTimestamp", ctypes.c_ulonglong),
        ("usCapabilityInformation", wintypes.USHORT),
        ("ulChCenterFrequency", wintypes.ULONG),
        ("wlanRateSet", WLAN_RATE_SET),
        ("ulIeOffset", wintypes.ULONG),
        ("ulIeSize", wintypes.ULONG),
    ]


class WLAN_BSS_LIST(ctypes.Structure):
    _fields_ = [
        ("dwTotalSize", wintypes.DWORD),
        ("dwNumberOfItems", wintypes.DWORD),
        ("wlanBssEntries", WLAN_BSS_ENTRY * 1),
    ]


def _mac(raw) -> str:
    return ":".join(f"{b:02x}" for b in raw)


class WindowsWifiReader(WifiReader):
    def __init__(self) -> None:
        try:
            self._lib = ctypes.WinDLL("wlanapi")
        except OSError as e:
            raise WifiUnavailable(f"wlanapi.dll indisponível: {e}") from e
        L = self._lib
        L.WlanOpenHandle.restype = wintypes.DWORD
        L.WlanOpenHandle.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.HANDLE),
        ]
        L.WlanCloseHandle.restype = wintypes.DWORD
        L.WlanCloseHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        L.WlanEnumInterfaces.restype = wintypes.DWORD
        L.WlanEnumInterfaces.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p,
            ctypes.POINTER(ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)),
        ]
        L.WlanQueryInterface.restype = wintypes.DWORD
        L.WlanQueryInterface.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.c_uint, ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint),
        ]
        L.WlanGetNetworkBssList.restype = wintypes.DWORD
        L.WlanGetNetworkBssList.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_uint,
            wintypes.BOOL, ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(WLAN_BSS_LIST)),
        ]
        L.WlanFreeMemory.restype = None
        L.WlanFreeMemory.argtypes = [ctypes.c_void_p]
        self._handle: wintypes.HANDLE | None = None
        self._freq_cache: dict[str, tuple[float, int | None]] = {}
        self._rssi_supported = True

    # ------------------------------------------------------------------ handle
    def _open(self) -> wintypes.HANDLE:
        if self._handle is not None:
            return self._handle
        version = wintypes.DWORD()
        handle = wintypes.HANDLE()
        err = self._lib.WlanOpenHandle(2, None, ctypes.byref(version), ctypes.byref(handle))
        if err == ERROR_SERVICE_NOT_ACTIVE:
            raise WifiUnavailable("Serviço de Wi-Fi do Windows (WlanSvc) não está ativo")
        if err != ERROR_SUCCESS:
            raise WifiUnavailable(f"WlanOpenHandle falhou (erro {err})")
        self._handle = handle
        return handle

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._lib.WlanCloseHandle(self._handle, None)
            except OSError:
                pass
            self._handle = None

    def _reset(self) -> None:
        self.close()

    # ------------------------------------------------------------------ leitura
    def read(self) -> WifiInfo | None:
        handle = self._open()
        plist = ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)()
        err = self._lib.WlanEnumInterfaces(handle, None, ctypes.byref(plist))
        if err == ERROR_ACCESS_DENIED:
            raise WifiAccessDenied("acesso negado ao listar adaptadores Wi-Fi")
        if err != ERROR_SUCCESS:
            self._reset()
            raise WifiUnavailable(f"WlanEnumInterfaces falhou (erro {err})")
        try:
            n = plist.contents.dwNumberOfItems
            if n == 0:
                return None
            array_type = WLAN_INTERFACE_INFO * n
            base = ctypes.addressof(plist.contents) + WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
            ifaces = array_type.from_address(base)
            # Prefere o adaptador conectado; senão, o primeiro.
            chosen = next((i for i in ifaces if i.isState == WLAN_STATE_CONNECTED), ifaces[0])
            guid = GUID.from_buffer_copy(chosen.InterfaceGuid)
            name = chosen.strInterfaceDescription
            state = chosen.isState
        finally:
            self._lib.WlanFreeMemory(plist)

        info = WifiInfo(connected=False, iface=name)
        if state != WLAN_STATE_CONNECTED:
            return info

        attrs = self._query(handle, guid, OPCODE_CURRENT_CONNECTION, WLAN_CONNECTION_ATTRIBUTES)
        if attrs is None or attrs.isState != WLAN_STATE_CONNECTED:
            return info
        assoc = attrs.wlanAssociationAttributes
        ssid_len = min(assoc.dot11Ssid.uSSIDLength, 32)
        info.connected = True
        info.ssid = bytes(assoc.dot11Ssid.ucSSID[:ssid_len]).decode("utf-8", errors="replace")
        info.bssid = _mac(assoc.dot11Bssid)
        info.signal_pct = float(assoc.wlanSignalQuality)
        info.rx_mbps = assoc.ulRxRate / 1000.0
        info.tx_mbps = assoc.ulTxRate / 1000.0
        info.phy = PHY_NAMES.get(assoc.dot11PhyType)

        rssi = None
        if self._rssi_supported:
            try:
                val = self._query(handle, guid, OPCODE_RSSI, wintypes.LONG)
                rssi = float(val.value) if val is not None else None
            except WifiAccessDenied:
                raise
            if rssi is None or not -120 <= rssi <= 0:
                rssi = None
                self._rssi_supported = False
        info.rssi_dbm = rssi if rssi is not None else dbm_from_pct(info.signal_pct)

        info.freq_mhz = self._frequency(handle, guid, info.bssid)
        info.band = band_from_freq(info.freq_mhz)
        info.channel = channel_from_freq(info.freq_mhz)
        if info.channel is None:
            ch = self._query(handle, guid, OPCODE_CHANNEL_NUMBER, wintypes.ULONG, strict=False)
            if ch is not None and 0 < ch.value < 300:
                info.channel = int(ch.value)
        return info

    def _query(self, handle, guid: GUID, opcode: int, ctype, strict: bool = True):
        size = wintypes.DWORD()
        pdata = ctypes.c_void_p()
        vtype = ctypes.c_uint()
        err = self._lib.WlanQueryInterface(
            handle, ctypes.byref(guid), opcode, None, ctypes.byref(size),
            ctypes.byref(pdata), ctypes.byref(vtype),
        )
        if err == ERROR_ACCESS_DENIED and strict:
            raise WifiAccessDenied(
                "o Windows negou acesso aos dados do Wi-Fi (serviço de localização desligado)"
            )
        if err != ERROR_SUCCESS or not pdata.value:
            return None
        try:
            if size.value < ctypes.sizeof(ctype):
                return None
            return ctype.from_buffer_copy(ctypes.string_at(pdata.value, ctypes.sizeof(ctype)))
        finally:
            self._lib.WlanFreeMemory(pdata)

    def _frequency(self, handle, guid: GUID, bssid: str) -> int | None:
        """Frequência central (MHz) do ponto de acesso, a partir da lista de redes vistas."""
        now = time.monotonic()
        cached = self._freq_cache.get(bssid)
        if cached:
            # Frequência conhecida vale por mais tempo; desconhecida é tentada de novo logo.
            ttl = BSS_REFRESH_S * 10 if cached[1] is not None else BSS_REFRESH_S
            if now - cached[0] < ttl:
                return cached[1]
        freq = None
        plist = ctypes.POINTER(WLAN_BSS_LIST)()
        err = self._lib.WlanGetNetworkBssList(
            handle, ctypes.byref(guid), None, DOT11_BSS_TYPE_ANY, False, None, ctypes.byref(plist)
        )
        if err == ERROR_SUCCESS and plist:
            try:
                n = plist.contents.dwNumberOfItems
                if n:
                    base = ctypes.addressof(plist.contents) + WLAN_BSS_LIST.wlanBssEntries.offset
                    entries = (WLAN_BSS_ENTRY * n).from_address(base)
                    for e in entries:
                        if _mac(e.dot11Bssid) == bssid:
                            freq = int(round(e.ulChCenterFrequency / 1000.0))
                            break
            finally:
                self._lib.WlanFreeMemory(plist)
        self._freq_cache = {bssid: (now, freq)}
        return freq
