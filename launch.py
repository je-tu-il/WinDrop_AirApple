"""Start WinDrop, then open its window without setup questions."""
import json
import threading
import urllib.error
import urllib.request
import webbrowser

from server import PORT, ShareServer, local_addresses


def main():
    url = f"http://localhost:{PORT}"
    try:
        with urllib.request.urlopen(url + "/health", timeout=1) as response:
            if json.load(response).get("service") == "WinDrop_AirApple":
                webbrowser.open(url, new=1)
                print("WinDrop est deja ouvert.")
                return 0
    except (OSError, ValueError):
        pass
    try:
        httpd = ShareServer(("0.0.0.0", PORT))
    except OSError:
        print(f"Impossible de demarrer : le port {PORT} est deja utilise.")
        return 1
    print(f"WinDrop est pret : {url}", flush=True)
    for address in local_addresses():
        print(f"Sur vos autres appareils : http://{address}:{PORT}", flush=True)
    print("Gardez cette fenetre ouverte. Ctrl+C pour arreter.", flush=True)
    opener = threading.Timer(.3, webbrowser.open, args=(url,), kwargs={"new": 1})
    opener.daemon = True
    opener.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nWinDrop est ferme.")
    finally:
        opener.cancel()
        httpd.server_close()
        httpd.state.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
