"""Start WinDrop in the background (notification-area icon) and open its window.

python launch.py               start (or reuse) WinDrop and open its window
python launch.py --background  start silently, e.g. at Windows sign-in
python launch.py --console     classic console mode, Ctrl+C to stop
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser

from server import (PORT, ShareServer, ShareState, address_label, data_dir, load_config,
                    local_addresses, save_config)

BASE_DIR = Path(__file__).resolve().parent
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def app_url(port=PORT):
    return f"http://localhost:{port}"


def find_app_browser():
    """Edge or Chrome can show WinDrop in its own window, without tabs or address bar."""
    candidates = []
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            candidates += [Path(root) / "Microsoft/Edge/Application/msedge.exe",
                           Path(root) / "Google/Chrome/Application/chrome.exe"]
    return next((str(path) for path in candidates if path.is_file()), None)


def open_window(url):
    browser = find_app_browser()
    if browser:
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1120,780"],
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return
        except OSError:
            pass
    webbrowser.open(url, new=1)


def running(port=PORT):
    try:
        with urllib.request.urlopen(app_url(port) + "/health", timeout=1) as response:
            return json.load(response).get("service") == "WinDrop_AirApple"
    except (OSError, ValueError):
        return False


# Start with Windows -----------------------------------------------------
def startup_command():
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    if windowless.is_file():
        executable = windowless
    return f'"{executable}" "{BASE_DIR / "launch.py"}" --background'


def startup_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, "WinDrop")[0])
    except OSError:
        return False


def set_startup(enabled):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, "WinDrop", 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, "WinDrop")
            except FileNotFoundError:
                pass


# Modes ------------------------------------------------------------------
def make_server(port):
    state = ShareState(data_file=data_dir() / "devices.json")
    return ShareServer(("0.0.0.0", port), state)


def run_console(port):
    url = app_url(port)
    if running(port):
        open_window(url)
        print("WinDrop est deja ouvert.")
        return 0
    try:
        httpd = make_server(port)
    except OSError:
        print(f"Impossible de demarrer : le port {port} est deja utilise.")
        return 1
    print(f"WinDrop est pret : {url}", flush=True)
    for address in local_addresses():
        print(f"{address_label(address)} : http://{address}:{port}", flush=True)
    print("Gardez cette fenetre ouverte. Ctrl+C pour arreter.", flush=True)
    if load_config().get("internet"):
        httpd.tunnel.on_change = lambda tunnel: tunnel.url and print(f"Depuis n'importe quel reseau : {tunnel.url}", flush=True)
        httpd.tunnel.start()
    threading.Timer(.3, open_window, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nWinDrop est ferme.")
    finally:
        httpd.tunnel.stop()
        httpd.hotspot.stop()
        httpd.server_close()
        httpd.state.close()
    return 0


def run_tray(port, show_window):
    from tray import TrayIcon, message_box

    from server import CustomHandler
    CustomHandler.log_message = lambda *args: None  # No per-request log in the background.
    url = app_url(port)
    if running(port):
        if show_window:
            open_window(url)
        return 0
    try:
        httpd = make_server(port)
    except OSError:
        message_box(f"WinDrop ne peut pas démarrer : le port {port} est déjà utilisé par un autre programme.")
        return 1
    config = load_config()
    tray = None

    def describe(tunnel=None):
        tunnel = tunnel or httpd.tunnel
        if tunnel.status == "on":
            return "WinDrop — visible depuis n'importe quel réseau"
        if tunnel.status == "starting":
            return "WinDrop — ouverture de l'accès Internet…"
        return "WinDrop — en attente sur le réseau local"

    def on_tunnel(tunnel):
        if tray:
            tray.set_tooltip(describe(tunnel))
            if tunnel.status == "error" and tunnel.error:
                tray.notify("Accès Internet interrompu", tunnel.error)

    def set_internet(enabled, remember=True):
        if remember:
            config["internet"] = enabled
            save_config(config)
        if enabled:
            httpd.tunnel.start()
        else:
            httpd.tunnel.stop()

    def on_event(event):
        if tray and event["type"] == "incoming" and event["recipient_is_host"]:
            tray.notify(f"{event['sender']} vous envoie un fichier", f"{event['filename']}\nCliquez pour l'accepter.")

    def toggle_startup():
        try:
            set_startup(not startup_enabled())
        except OSError as error:
            message_box(f"Impossible de modifier le démarrage automatique : {error}")

    def menu():
        tunnel = httpd.tunnel
        internet_label = "Visible depuis n'importe quel réseau" if tunnel.available \
            else "Visible depuis n'importe quel réseau (cloudflared requis)"
        return [
            ("Ouvrir WinDrop", lambda: open_window(url), False, True),
            None,
            (internet_label, lambda: set_internet(tunnel.status in ("off", "error")),
             tunnel.status in ("on", "starting"), tunnel.available),
            (f"Réseau Wi-Fi hors ligne ({httpd.hotspot.ssid})" if httpd.hotspot.status in ("on", "starting")
             else "Créer un réseau Wi-Fi hors ligne",
             lambda: httpd.hotspot.stop() if httpd.hotspot.status in ("on", "starting") else httpd.hotspot.start(),
             httpd.hotspot.status in ("on", "starting"), httpd.hotspot.available),
            ("Ouvrir au démarrage de Windows", toggle_startup, startup_enabled(), True),
            None,
            ("Quitter WinDrop", lambda: tray.stop(), False, True),
        ]

    def on_hotspot(hotspot):
        if tray and hotspot.status == "on":
            tray.notify("Réseau Wi-Fi WinDrop actif", f"{hotspot.ssid} — rejoignez-le depuis votre téléphone, sans Internet.")
        elif tray and hotspot.status == "error" and hotspot.error:
            tray.notify("Réseau Wi-Fi WinDrop", hotspot.error)

    def shutdown():
        httpd.shutdown()
        httpd.tunnel.stop()
        httpd.hotspot.stop()
        httpd.server_close()
        httpd.state.close()

    httpd.tunnel.on_change = on_tunnel
    httpd.hotspot.on_change = on_hotspot
    httpd.state.listeners.append(on_event)
    httpd.startup_get, httpd.startup_set = startup_enabled, set_startup
    httpd.on_internet_toggle = lambda enabled: (config.__setitem__("internet", enabled), save_config(config))
    tray = TrayIcon(BASE_DIR / "app.ico", describe(), lambda: open_window(url), menu, shutdown)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    if config.get("internet") and httpd.tunnel.available:
        httpd.tunnel.start()
    if show_window:
        threading.Timer(.3, open_window, args=(url,)).start()
    else:
        tray.notify("WinDrop est prêt", "WinDrop tourne en arrière-plan. Cliquez sur l'icône pour l'ouvrir.")
    tray.run()
    return 0


def main():
    parser = argparse.ArgumentParser(description="Lancer WinDrop")
    parser.add_argument("--background", action="store_true", help="démarrer sans ouvrir de fenêtre")
    parser.add_argument("--console", action="store_true", help="mode console (sans icône)")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if sys.stderr is None:  # pythonw.exe has no console: keep logs in a file.
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        sys.stderr = sys.stdout = open(folder / "windrop.log", "a", encoding="utf-8", buffering=1)
    if args.console or os.name != "nt":
        return run_console(args.port)
    return run_tray(args.port, show_window=not args.background)


if __name__ == "__main__":
    raise SystemExit(main())
