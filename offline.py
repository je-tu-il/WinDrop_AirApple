"""Offline sharing helpers for Windows: network interfaces, Wi-Fi Direct access point, Bluetooth tools.

- network_interfaces(): IPv4 addresses with the adapter description (ctypes, no dependency).
- WifiHotspot: the PC creates its own Wi-Fi network (Wi-Fi Direct "legacy" access point) that
  iPhones and Android phones join like a normal Wi-Fi, without a box or Internet.
  Needs the optional `winrt-*` packages (see requirements-offline.txt).
- open_bluetooth(): Windows tools for Bluetooth file transfer (Android) and the iPhone
  Bluetooth personal hotspot (PAN), which gives an IP link over Bluetooth only.
"""
from __future__ import annotations

import asyncio
import ctypes
import ipaddress
import os
from pathlib import Path
import secrets
import socket
import string
import subprocess
import threading

HOTSPOT_ADDRESS = "192.168.137.1"  # Address Windows gives itself as Wi-Fi Direct group owner.


# Network interfaces ------------------------------------------------------
class _SocketAddress(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _UnicastAddress(ctypes.Structure):
    pass


_UnicastAddress._fields_ = [("Length", ctypes.c_ulong), ("Flags", ctypes.c_ulong),
                            ("Next", ctypes.POINTER(_UnicastAddress)), ("Address", _SocketAddress)]


class _AdapterAddresses(ctypes.Structure):
    pass


_AdapterAddresses._fields_ = [("Length", ctypes.c_ulong), ("IfIndex", ctypes.c_ulong),
                              ("Next", ctypes.POINTER(_AdapterAddresses)), ("AdapterName", ctypes.c_char_p),
                              ("FirstUnicastAddress", ctypes.POINTER(_UnicastAddress)),
                              ("FirstAnycastAddress", ctypes.c_void_p), ("FirstMulticastAddress", ctypes.c_void_p),
                              ("FirstDnsServerAddress", ctypes.c_void_p), ("DnsSuffix", ctypes.c_wchar_p),
                              ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p),
                              ("PhysicalAddress", ctypes.c_ubyte * 8), ("PhysicalAddressLength", ctypes.c_ulong),
                              ("Flags", ctypes.c_ulong), ("Mtu", ctypes.c_ulong), ("IfType", ctypes.c_ulong),
                              ("OperStatus", ctypes.c_int)]


def network_interfaces():
    """[(ipv4, description, friendly name)] for adapters that are up. Empty outside Windows."""
    if os.name != "nt":
        return []
    try:
        iphlpapi = ctypes.WinDLL("iphlpapi")
    except OSError:
        return []
    size = ctypes.c_ulong(16384)
    for _ in range(3):
        buffer = ctypes.create_string_buffer(size.value)
        result = iphlpapi.GetAdaptersAddresses(socket.AF_INET, 0x0e, None, buffer, ctypes.byref(size))
        if result == 0:
            break
        if result != 111:  # ERROR_BUFFER_OVERFLOW: retry with the size Windows asked for.
            return []
    else:
        return []
    found = []
    adapter = ctypes.cast(buffer, ctypes.POINTER(_AdapterAddresses))
    while adapter:
        unicast = adapter.contents.FirstUnicastAddress if adapter.contents.OperStatus == 1 else None
        while unicast:
            sockaddr = unicast.contents.Address.lpSockaddr
            raw = ctypes.string_at(sockaddr, 8)
            if int.from_bytes(raw[:2], "little") == socket.AF_INET:
                found.append((socket.inet_ntoa(raw[4:8]), adapter.contents.Description or "",
                              adapter.contents.FriendlyName or ""))
            unicast = unicast.contents.Next
        adapter = adapter.contents.Next
    return found


def classify(address, description=""):
    """Return (kind, label). kind: lan, vpn, bluetooth, hotspot, virtual, public."""
    ip = ipaddress.ip_address(address)
    text = description.lower()
    if "bluetooth" in text:
        return "bluetooth", "Bluetooth (hors ligne)"
    if "wi-fi direct" in text or address == HOTSPOT_ADDRESS:
        return "hotspot", "Réseau Wi-Fi WinDrop (hors ligne)"
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return "vpn", "Tailscale / VPN (tous réseaux)"
    if any(word in text for word in ("hyper-v", "virtual ethernet", "vethernet", "wsl", "virtualbox", "vmware")):
        return "virtual", "Machine virtuelle"
    if ip in ipaddress.ip_network("172.20.10.0/28"):
        return "lan", "Partage de connexion iPhone"
    if ip.is_private:
        return "lan", "Wi-Fi" if "wi-fi" in text or "wireless" in text else "Réseau local"
    return "public", "Adresse publique"


# Wi-Fi Direct access point -----------------------------------------------
def _hotspot_modules():
    try:
        from winrt.windows.devices import wifidirect
        from winrt.windows.security.credentials import PasswordCredential
        return wifidirect, PasswordCredential
    except Exception:
        return None


def _tethering_available():
    try:
        from winrt.windows.networking.networkoperators import NetworkOperatorTetheringManager  # noqa: F401
        from winrt.windows.networking.connectivity import NetworkInformation  # noqa: F401
        return True
    except Exception:
        return False


def new_credentials():
    alphabet = string.ascii_lowercase + string.digits
    suffix = "".join(secrets.choice(string.digits) for _ in range(4))
    password = "".join(secrets.choice(alphabet) for _ in range(12))
    return f"WinDrop-{suffix}", password


class WifiHotspot:
    STATUS = {0: "starting", 1: "on", 2: "off", 3: "error"}

    def __init__(self, credentials=None, on_change=None):
        self.credentials = credentials  # Callable returning (ssid, password), saved by the caller.
        self.on_change = on_change
        self.lock = threading.Lock()
        self.publisher = None
        self.listener = None
        self.devices = []
        self.status = "off"
        self.error = None
        self.ssid = None
        self.password = None
        self.manager = None  # Mobile Hotspot manager while it is the active backend.
        self.saved_config = None  # The user's own hotspot name/password, restored on stop.
        self.mode = None

    @property
    def available(self):
        return os.name == "nt" and (_tethering_available() or _hotspot_modules() is not None)

    def info(self, port):
        on = self.status in ("on", "starting")
        return {"available": self.available, "status": self.status, "error": self.error,
                "ssid": self.ssid if on else None, "password": self.password if on else None,
                "url": f"http://{self.address()}:{port}" if on else None}

    @staticmethod
    def address():
        for ip, description, _ in network_interfaces():
            if "wi-fi direct" in description.lower() or ip.startswith("192.168.137."):
                return ip
        return HOTSPOT_ADDRESS

    def _changed(self):
        if self.on_change:
            try:
                self.on_change(self)
            except Exception:
                pass

    # Windows Mobile Hotspot, forced to 2.4 GHz: unlike a Wi-Fi Direct group
    # it is a real access point that iPhones list, even when the PC itself is
    # connected on 6 GHz (where Wi-Fi Direct follows that channel and stays invisible).
    def _tethering_manager(self):
        from winrt.windows.networking.connectivity import NetworkInformation
        from winrt.windows.networking.networkoperators import NetworkOperatorTetheringManager
        profiles = [NetworkInformation.get_internet_connection_profile()]
        profiles += list(NetworkInformation.get_connection_profiles())
        for profile in profiles:
            if profile is None:
                continue
            try:
                if int(NetworkOperatorTetheringManager.get_tethering_capability_from_connection_profile(profile)) == 0:
                    return NetworkOperatorTetheringManager.create_from_connection_profile(profile)
            except Exception:
                continue
        return None

    async def _start_tethering(self):
        from winrt.windows.networking.networkoperators import TetheringWiFiBand
        manager = self._tethering_manager()
        if manager is None:
            return False
        config = manager.get_current_access_point_configuration()
        if self.saved_config is None:
            self.saved_config = (config.ssid, config.passphrase, config.band)
        config.ssid, config.passphrase = self.ssid, self.password
        try:
            if config.is_band_supported(TetheringWiFiBand.TWO_POINT_FOUR_GIGAHERTZ):
                config.band = TetheringWiFiBand.TWO_POINT_FOUR_GIGAHERTZ
        except Exception:
            pass
        await manager.configure_access_point_async(config)
        if int(manager.tethering_operational_state) != 1:
            result = await manager.start_tethering_async()
            if int(result.status) != 0:
                await self._restore(manager)
                return False
        self.manager = manager
        return True

    async def _restore(self, manager):
        if self.saved_config is None:
            return
        try:
            config = manager.get_current_access_point_configuration()
            config.ssid, config.passphrase, config.band = self.saved_config
            await manager.configure_access_point_async(config)
        except Exception:
            pass
        self.saved_config = None

    async def _stop_tethering(self):
        manager, self.manager = self.manager, None
        if manager is None:
            return
        try:
            await manager.stop_tethering_async()
        except Exception:
            pass
        await self._restore(manager)

    def start(self):
        if os.name == "nt" and self.manager is None and _tethering_available():
            with self.lock:
                self.ssid, self.password = self.credentials() if self.credentials else new_credentials()
            try:
                if asyncio.run(self._start_tethering()):
                    self.status, self.error, self.mode = "on", None, "hotspot"
                    self._changed()
                    return
            except Exception:
                pass
        elif self.manager is not None:
            return
        self.mode = "direct"
        modules = _hotspot_modules()
        if not modules or os.name != "nt":
            self.status, self.error = "error", "Module Wi-Fi Direct absent : pip install -r requirements-offline.txt"
            self._changed()
            return
        wifidirect, PasswordCredential = modules
        with self.lock:
            if self.publisher and self.status in ("on", "starting"):
                return
            self.ssid, self.password = self.credentials() if self.credentials else new_credentials()
            try:
                publisher = wifidirect.WiFiDirectAdvertisementPublisher()
                advertisement = publisher.advertisement
                advertisement.listen_state_discoverability = wifidirect.WiFiDirectAdvertisementListenStateDiscoverability.NORMAL
                legacy = advertisement.legacy_settings
                legacy.is_enabled = True
                legacy.ssid = self.ssid
                credential = PasswordCredential()
                credential.password = self.password
                legacy.passphrase = credential
                self.generation = getattr(self, "generation", 0) + 1
                generation = self.generation  # WinRT hands back a new wrapper object: compare generations.
                publisher.add_status_changed(lambda sender, event: self._on_status(generation, event))
                listener = wifidirect.WiFiDirectConnectionListener()
                listener.add_connection_requested(self._on_request)
                self.publisher, self.listener = publisher, listener
                self.status, self.error = "starting", None
                publisher.start()
            except Exception as error:  # The radio may be off or busy.
                self.publisher = self.listener = None
                self.status, self.error = "error", f"Impossible de créer le réseau : {error}"
        self._changed()

    def _on_status(self, generation, event):
        status = self.STATUS.get(int(event.status), "off")
        error = int(event.error)
        with self.lock:
            if generation != getattr(self, "generation", 0) or self.publisher is None:
                return
            self.status = status
            if status == "error":
                self.error = {1: "Le Wi-Fi du PC est désactivé.", 2: "Le Wi-Fi est déjà utilisé par un autre partage (point d’accès mobile ?)."}.get(
                    error, "Windows a interrompu le réseau Wi-Fi WinDrop.")
        self._changed()

    def _on_request(self, listener, event):
        """Accept phones joining the network and keep a reference so Windows keeps the link."""
        try:
            request = event.get_connection_request()
            device_id = request.device_information.id
        except Exception:
            return
        wifidirect = _hotspot_modules()[0]

        def accept():
            try:
                device = asyncio.run(_await(wifidirect.WiFiDirectDevice.from_id_async(device_id)))
                if device is not None:
                    with self.lock:
                        self.devices.append(device)
                        del self.devices[:-16]
            except Exception:
                pass
        threading.Thread(target=accept, daemon=True).start()

    def stop(self):
        if self.manager is not None:
            try:
                asyncio.run(self._stop_tethering())
            except Exception:
                self.manager = None
        with self.lock:
            publisher, self.publisher, self.listener = self.publisher, None, None
            self.devices.clear()
            self.status, self.error = "off", None
        if publisher:
            try:
                publisher.stop()
            except Exception:
                pass
        self._changed()


async def _await(operation):
    return await operation


# Bluetooth ---------------------------------------------------------------
def fsquirt():
    path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "fsquirt.exe"
    return path if path.is_file() else None


BLUETOOTH_ACTIONS = {
    # iPhone: Devices and Printers, where "Connect using > Access point" joins its Bluetooth hotspot.
    "pan": ["explorer.exe", "shell:::{A8A91A66-3A7D-4424-8D24-04E180695C7A}"],
    "settings": ["explorer.exe", "ms-settings:bluetooth"],
}


def open_bluetooth(action):
    if os.name != "nt":
        raise OSError("Disponible uniquement sous Windows.")
    if action in ("send", "receive"):
        tool = fsquirt()
        if not tool:
            raise OSError("L’outil de transfert Bluetooth de Windows est introuvable.")
        command = [str(tool), f"-{action}"]
    elif action in BLUETOOTH_ACTIONS:
        command = BLUETOOTH_ACTIONS[action]
    else:
        raise ValueError(action)
    subprocess.Popen(command, close_fds=True)
