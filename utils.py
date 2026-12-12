# Berry Anki Add-on
# Cross-platform utility for finding connected Bluetooth devices.

import sys
import subprocess
import os
import json
import re
import time
import copy
from typing import List, Dict, Any

def device_key(address: str, name: str = "") -> str:
    """Stable, config-safe identifier for a device (no dots, lowercase).

    Prefers the Bluetooth MAC address; falls back to a sanitized name."""
    text = str(address or "")
    match = re.search(r"([0-9A-Fa-f]{2}[:\-_]?){5}[0-9A-Fa-f]{2}", text)
    if match:
        return "mac_" + re.sub(r"[^0-9a-f]", "", match.group(0).lower())
    base = re.sub(r"[^0-9a-z]+", "_", (name or text).lower()).strip("_")
    return "name_" + (base or "unknown")


def _make_device(name: str, address: str, connected: bool) -> Dict[str, Any]:
    return {
        "name": name.strip(),
        "type": classify_device(name),
        "address": address,
        "key": device_key(address, name),
        "connected": bool(connected),
    }


_CACHE = {"time": 0.0, "devices": None}


def get_devices(max_age: float = 10.0) -> List[Dict[str, Any]]:
    """
    Returns every paired/known Bluetooth device, each with a "connected" flag.

    Results are cached for `max_age` seconds so that frequent deck-browser
    refreshes (and settings toggles) don't re-run the OS query every time.
    Pass max_age=0 to force a fresh scan.
    """
    now = time.monotonic()
    if _CACHE["devices"] is not None and now - _CACHE["time"] < max_age:
        return copy.deepcopy(_CACHE["devices"])
    devices = _scan_devices()
    _CACHE["time"] = time.monotonic()
    _CACHE["devices"] = copy.deepcopy(devices)
    return devices


def cached_devices():
    """Last scan result (any age), or None if nothing has been scanned yet.
    Never blocks — used for instant rendering."""
    if _CACHE["devices"] is None:
        return None
    return copy.deepcopy(_CACHE["devices"])


def _scan_devices() -> List[Dict[str, Any]]:
    platform = sys.platform
    if platform == "darwin":  # macOS
        devices = get_macos_devices()
    elif platform == "win32":  # Windows
        devices = get_windows_devices()
    elif platform.startswith("linux"):  # Linux
        devices = get_linux_devices()
    else:
        print(f"Berry: Unsupported platform '{platform}'")
        return []

    # De-duplicate by key, keeping the "connected" entry if any copy is connected.
    merged: Dict[str, Dict[str, Any]] = {}
    for device in devices:
        existing = merged.get(device["key"])
        if existing is None:
            merged[device["key"]] = device
        elif device.get("connected") and not existing.get("connected"):
            existing["connected"] = True
    return list(merged.values())


def get_connected_devices() -> List[Dict[str, Any]]:
    """Backwards-compatible helper: only devices that are actively connected."""
    return [d for d in get_devices() if d.get("connected")]


def _hidden_startupinfo():
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


def get_windows_devices() -> List[Dict[str, Any]]:
    """
    Fetches paired Bluetooth devices on Windows plus their live connection state.

    Only the device-level PnP nodes (BTHENUM\\DEV_xxx / BTHLE\\DEV_xxx) are used,
    which gives exactly one entry per paired device and skips the adapter
    itself and all the profile/service sub-nodes. Connection state comes from
    the DEVPKEY_Device_IsConnected property.
    """
    devices = get_windows_devices_paired()
    if devices is None:
        # Query failed entirely; fall back to the old keyword-filtered list.
        return get_windows_devices_pnp()
    return devices


def get_windows_devices_paired():
    ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$key = '{83DA6326-97A6-4088-9453-A1923F573B29} 15'
$devs = @(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue |
  Where-Object { $_.InstanceId -match '^(BTHENUM|BTHLE)\\DEV_' })
$props = @{}
if ($devs.Count -gt 0) {
  # One batched property query instead of one call per device.
  $devs | Get-PnpDeviceProperty -KeyName $key -ErrorAction SilentlyContinue |
    ForEach-Object { $props[$_.InstanceId] = $_.Data }
}
$out = @($devs | ForEach-Object {
  [pscustomobject]@{ Name = $_.FriendlyName; Id = $_.InstanceId; Connected = $props[$_.InstanceId] }
})
ConvertTo-Json -InputObject @($out) -Compress
"""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, check=True, timeout=15,
            startupinfo=_hidden_startupinfo(), encoding="utf-8", errors="replace",
        )
        raw = result.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        devices = []
        for info in data or []:
            name = (info or {}).get("Name")
            if not name:
                continue
            devices.append(_make_device(name, info.get("Id", ""), info.get("Connected") is True))
        return devices
    except FileNotFoundError:
        print("Berry Error: PowerShell is not available on this system.")
    except Exception as e:
        print(f"Berry Error: Could not get paired devices on Windows. {e}")
    return None


def get_windows_devices_winrt() -> List[Dict[str, Any]]:
    """
    Uses PowerShell and WinRT to get genuinely CONNECTED devices.
    """
    devices = []
    try:
        # PowerShell script using WinRT APIs
        # Protocol IDs:
        # {e0cbf06c-cd8b-4647-bb8a-263b43f0f974} = Bluetooth Classic
        # {bb7bb05e-5972-42b5-94fc-76eaa7084d49} = Bluetooth LE
        ps_script = """
        [Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType=WindowsRuntime] | Out-Null
        $aqs = 'System.Devices.Aep.IsConnected:=System.StructuredQueryType.Boolean#True AND (System.Devices.Aep.ProtocolId:="{e0cbf06c-cd8b-4647-bb8a-263b43f0f974}" OR System.Devices.Aep.ProtocolId:="{bb7bb05e-5972-42b5-94fc-76eaa7084d49}")'
        $devices = [Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($aqs).GetAwaiter().GetResult()
        $devices | Select-Object Name, Id | ConvertTo-Json
        """
        
        cmd = ["powershell", "-Command", ps_script]
        
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=15, startupinfo=si, encoding='utf-8', errors='replace'
        )
        
        if not result.stdout.strip():
            return []

        data = json.loads(result.stdout)
        
        if isinstance(data, dict):
            data = [data]
            
        for device_info in data:
            name = device_info.get("Name")
            if name:
                devices.append(_make_device(name, device_info.get("Id", ""), True))
                
    except Exception as e:
        print(f"Berry Error: WinRT discovery failed. {e}")
        # Could fallback here if needed
        
    return devices

def get_windows_devices_pnp() -> List[Dict[str, Any]]:
    """
    PnP method. Fetches actively connected Bluetooth devices.
    """
    devices = []
    try:
        # PowerShell command to get Bluetooth devices
        # NOTE: Windows PowerShell cannot reliably distinguish "paired" from "actively connected"
        # This will show all paired devices with Status = OK (which includes connected devices)
        # The aggressive filtering below removes system artifacts (RFCOMM, Services, etc.)
        cmd = [
            "powershell",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-PnpDevice -Class 'Bluetooth' | Where-Object { $_.Status -eq 'OK' } | Select-Object FriendlyName, DeviceID | ConvertTo-Json"
        ]
        
        # startupinfo to prevent the console window from appearing
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=10, startupinfo=si, encoding='utf-8', errors='replace'
        )
        
        data = json.loads(result.stdout)
        
        # If there's only one device, it's not a list, so we make it one
        if isinstance(data, dict):
            data = [data]
            
        for device_info in data:
            name = device_info.get("FriendlyName")
            if name:
                # Filter out internal/service devices
                name_lower = name.lower()
                invalid_keywords = [
                    "enumerator", "enumerador", 
                    "avrcp", "a2dp", "hfp", "hands-free",
                    "le bluetooth", "le_bluetooth",
                    "rfcomm", "protocol", "tdi",
                    "service", "serviço",
                    "intel", "realtek", "qualcomm", "mediatek", # Adapters
                    "wireless bluetooth", "microsoft bluetooth",
                    "generic bluetooth", "oobe", "gatt", "endpoint", "generic",
                    "aadp", "iap", "spp"
                ]
                
                if any(keyword in name_lower for keyword in invalid_keywords):
                    continue
                    
                # Legacy fallback can't tell connected from paired.
                devices.append(_make_device(name, device_info.get("DeviceID", ""), False))

    except FileNotFoundError:
        print("Berry Error: PowerShell is not available on this system.")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        print(f"Berry Error: Could not get devices on Windows. {e}")
    except Exception as e:
        print(f"Berry Error: An unexpected error occurred on Windows. {e}")
        
    return devices

def _bluetoothctl_devices(*args) -> Dict[str, str]:
    """Runs `bluetoothctl <args>` and returns {address: name}."""
    found = {}
    try:
        result = subprocess.run(
            ["bluetoothctl", *args], capture_output=True, text=True, timeout=10
        )
        pattern = re.compile(r"Device\s([0-9A-Fa-f:]{17})\s(.+)")
        for line in result.stdout.splitlines():
            match = pattern.search(line)
            if match:
                address, name = match.groups()
                found[address.strip()] = name.strip()
    except FileNotFoundError:
        raise
    except Exception as e:
        print(f"Berry Error: bluetoothctl {' '.join(args)} failed. {e}")
    return found


def get_linux_devices() -> List[Dict[str, Any]]:
    """
    Fetches paired Bluetooth devices on Linux using bluetoothctl.
    """
    devices = []
    try:
        connected = _bluetoothctl_devices("devices", "Connected")
        paired = _bluetoothctl_devices("devices", "Paired")
        if not paired:
            paired = _bluetoothctl_devices("paired-devices")  # older BlueZ
        all_devices = dict(paired)
        all_devices.update(connected)
        for address, name in all_devices.items():
            devices.append(_make_device(name, address, address in connected))
    except FileNotFoundError:
        print("Berry Error: 'bluetoothctl' command not found. Please ensure bluez-utils is installed.")
    except Exception as e:
        print(f"Berry Error: An unexpected error occurred on Linux. {e}")
    return devices


def get_macos_devices() -> List[Dict[str, Any]]:
    """
    Fetches connected Bluetooth devices on macOS using system_profiler.
    """
    devices = []
    try:
        cmd = ["system_profiler", "SPBluetoothDataType", "-json"]
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=10
        )
        data = json.loads(result.stdout)
        
        bluetooth_sections = data.get("SPBluetoothDataType", [])
        if not bluetooth_sections:
            return []

        section = bluetooth_sections[0]
        # Look for both legacy and current keys
        groups = (
            (section.get("device_connected") or section.get("devices_connected") or [], True),
            (section.get("device_not_connected") or section.get("devices_not_connected") or [], False),
        )
        for device_list, is_connected in groups:
            for device_dict in device_list:
                for device_name, device_info in device_dict.items():
                    address = (device_info or {}).get("device_address", "")
                    devices.append(_make_device(device_name, address, is_connected))

    except Exception as e:
        print(f"Berry Error: Could not get devices via system_profiler. {e}")

    return devices

def classify_device(name: str) -> str:
    """A simple function to guess the device type from its name."""
    name_lower = name.lower()
    if "keyboard" in name_lower:
        return "keyboard"
    if "mouse" in name_lower or "trackpad" in name_lower:
        return "mouse"
    if "headphone" in name_lower or "headset" in name_lower or "buds" in name_lower or "airpods" in name_lower or "wh-1000xm5" in name_lower:
        return "headphone"
    if "controller" in name_lower or "gamepad" in name_lower:
        return "controller"
    if "imac" in name_lower or "macbook" in name_lower or "pc" in name_lower:
        return "computer"
    return "bluetooth" # Default icon
